/* Talk page: loads the play, the avatar and the Dograh widget (headless), and keeps them in sync. */
(function () {
  "use strict";

  var $ = function (id) { return document.getElementById(id); };
  var slug = decodeURIComponent(location.pathname.split("/").filter(Boolean).pop() || "");
  var params = new URLSearchParams(location.search);
  if (new URLSearchParams(location.search).get("size") === "full") document.documentElement.classList.add("size-full");
  var embedded = location.pathname.indexOf("/embed/") === 0;
  if (embedded) {
    document.documentElement.classList.add("embedded");
    if (!params.get("src")) params.set("src", "website");
  }
  var state = { run: null, widget: null, renderer: null, audioCtx: null, connected: false, ended: false,
                connectedAt: 0, workflowRunId: null, blocked: "" };

  function show(id, on) { $(id).hidden = !on; }
  function setStatus(text) { $("status").textContent = text || ""; }
  function fail(text) {
    show("loading", false);
    $("error").textContent = text;
    show("error", true);
    // Nothing to start: hide the controls so the message stands alone
    show("start", false);
    show("note", false);
  }

  async function api(path, body) {
    var res = await fetch(path, body ? {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    } : {});
    if (!res.ok) {
      var detail = "Something went wrong";
      try { detail = (await res.json()).detail || detail; } catch (e) { /* keep default */ }
      var err = new Error(detail);
      err.status = res.status;
      throw err;
    }
    return res.json();
  }

  function sendEvent(type, extra) {
    if (!state.run) return;
    var body = Object.assign({ token: state.run.token, type: type }, extra || {});
    var url = "/api/public/runs/" + state.run.run_id + "/events";
    if (type === "ended" && navigator.sendBeacon && document.visibilityState === "hidden") {
      navigator.sendBeacon(url, new Blob([JSON.stringify(body)], { type: "application/json" }));
      return;
    }
    fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
                 keepalive: true }).catch(function () { /* best effort */ });
  }

  function ensureAudio() {
    if (!state.audioCtx) {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      state.audioCtx = new Ctx();
      if (state.renderer) state.renderer.useAudioContext(state.audioCtx);
    }
    if (state.audioCtx.state === "suspended") state.audioCtx.resume();
    return state.audioCtx;
  }

  function loadWidget(widget, context) {
    return new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = widget.src;
      s.async = true;
      Object.keys(widget.attrs || {}).forEach(function (k) { s.setAttribute(k, widget.attrs[k]); });
      s.setAttribute("data-dograh-context", JSON.stringify(context));
      var host = "";
      try { host = new URL(widget.src, location.href).host; } catch (e) { /* invalid URL */ }
      var loaded = false;
      s.onload = function () { loaded = true; };
      s.onerror = function () {
        console.error("[OctaveBroadcast] Failed to load the Dograh widget from", widget.src);
        reject(new Error("The voice agent could not be loaded from " + host + ". Check your connection."));
      };
      document.body.appendChild(s);
      var started = Date.now();
      (function wait() {
        if (window.DograhWidget) return resolve(window.DograhWidget);
        var waited = Date.now() - started;
        if (loaded && waited > 2000) {
          // The file arrived but did not define the widget API: wrong URL or not Dograh's widget script
          console.error("[OctaveBroadcast] Loaded", widget.src, "but window.DograhWidget is missing");
          return reject(new Error("The voice agent script from " + host + " isn't Dograh's widget. Check the embed code."));
        }
        if (waited > 30000) {
          console.error("[OctaveBroadcast] No response from", widget.src);
          return reject(new Error("The voice agent server (" + host + ") didn't respond. Please try again."));
        }
        setTimeout(wait, 150);
      })();
    });
  }

  function wireWidget(W) {
    W.onStatusChange(function (status, text) {
      if (status === "connecting") setStatus("Connecting…");
      else if (status === "connected") setStatus("Connected. You can talk any time.");
      else if (status === "failed") setStatus(text || "Could not connect. Please try again.");
    });
    W.onCallConnected(function (p) {
      state.connected = true;
      state.connectedAt = Date.now();
      state.workflowRunId = p && p.workflowRunId;
      sendEvent("connected", { workflow_run_id: state.workflowRunId || null });
      if (state.renderer) state.renderer.setCallActive(true);
    });
    W.onCallDisconnected(function (p) {
      var secs = p && typeof p.durationSeconds === "number" ? p.durationSeconds : (Date.now() - state.connectedAt) / 1000;
      finish(secs);
    });
    W.onCallEnd(function () { finish(null); });
    W.onError(function (err) {
      console.error("[Dograh]", err);
      setStatus((err && err.message) || "The voice agent reported an error.");
    });
  }

  function finish(seconds) {
    if (!state.ended) {
      state.ended = true;
      var extra = {};
      if (seconds != null) extra.duration_seconds = Math.max(0, Math.round(seconds * 10) / 10);
      if (state.workflowRunId) extra.workflow_run_id = state.workflowRunId;
      sendEvent("ended", extra);
      // Prepare tracking for a possible next conversation before the viewer taps "Start again"
      reopenRun();
    }
    if (state.renderer) state.renderer.setCallActive(false);
    show("end", false);
    show("start", true);
    $("start").disabled = false;
    $("start-label").textContent = "Start again";
    setStatus(state.connected ? "Thanks for talking with me." : "The call ended.");
  }

  function onStart() {
    if (!state.widget) return;
    if (state.blocked) { setStatus(state.blocked); $("start").disabled = true; return; }
    // Everything here runs inside the tap, which phones require for audio and the microphone
    ensureAudio();
    if (state.renderer) state.renderer.unlock();
    if (state.ended) {
      // A new conversation (its run was opened when the previous one ended)
      state.ended = false;
      state.connected = false;
      state.workflowRunId = null;
    }
    try {
      state.widget.start();
    } catch (e) {
      setStatus("Could not start: " + e.message);
      return;
    }
    sendEvent("started");
    show("start", false);
    show("end", true);
    show("note", false);
    setStatus("Connecting…");
  }

  function reopenRun() {
    api("/api/public/runs", runBody()).then(function (run) {
      state.run = run;
      if (state.widget && state.widget.setContext) state.widget.setContext(contextFor(run));
    }).catch(function (e) {
      // The workspace was paused or ran out of minutes while this page was open
      if (e.status === 403) state.blocked = e.message;
    });
  }

  function runBody() {
    return { slug: slug, viewer_id: params.get("v") || "", name: params.get("name") || "", source: params.get("src") || "" };
  }

  function contextFor(run) {
    var ctx = { ob_run: run.run_id, play: slug };
    if (params.get("v")) ctx.viewer_id = params.get("v").slice(0, 120);
    if (params.get("name")) ctx.name = params.get("name").slice(0, 120);
    if (params.get("src")) ctx.source = params.get("src").slice(0, 120);
    return ctx;
  }

  function setupTestMode() {
    show("test", true);
    var audio = $("test-audio");
    $("test-file").addEventListener("change", function (ev) {
      var file = ev.target.files && ev.target.files[0];
      if (!file) return;
      ensureAudio();
      state.renderer.attachElement(audio);
      state.renderer.unlock();
      audio.src = URL.createObjectURL(file);
      audio.play();
    });
  }

  // Size the avatar to two-thirds of the space. On wide screens, match the video's shape so there are no
  // black bars; on tall screens (phones), fill the box and crop the sides, keeping the face centred.
  function fitAvatar() {
    var canvas = $("avatar");
    var m = state.renderer && state.renderer.m;
    if (!m || document.documentElement.classList.contains("size-full")) return;
    var view = canvas.parentElement;
    var w = view.clientWidth * 2 / 3, h = view.clientHeight * 2 / 3;
    var ar = m.frame.w / m.frame.h;
    if (w / h > ar) w = h * ar;           // box wider than the video: no side bars
    canvas.style.width = Math.round(w) + "px";
    canvas.style.height = Math.round(h) + "px";
  }

  async function init() {
    var info;
    try {
      info = await api("/api/public/plays/" + encodeURIComponent(slug));
    } catch (e) {
      return fail(e.message || "This link is not active.");
    }
    document.title = info.title;
    $("title").textContent = info.title;
    if (info.available === false) return fail(info.message || "This broadcast isn't available right now.");

    if (!info.avatar_ready) return fail("This avatar is still being prepared. Please try again a little later.");
    try {
      state.renderer = new window.AvatarRenderer($("avatar"), {
        motion: params.get("motion") === "always" ? "always" : "speech",
        headMotion: params.get("headmotion") !== "0",
      });
      $("start-label").textContent = "Getting ready…";
      await state.renderer.load(info.manifest_url, function (f) {
        var pct = Math.round(f * 100);
        $("loading").textContent = "Loading the avatar… " + pct + "%";
        $("start-label").textContent = "Getting ready… " + pct + "%";
      });
      state.renderer.start();
      fitAvatar();
      window.addEventListener("resize", fitAvatar);
    } catch (e) {
      return fail("The avatar could not be loaded. Please refresh the page.");
    }
    show("loading", false);
    $("start-label").textContent = "Connecting to the voice agent…";

    if (params.get("test") === "1") setupTestMode();
    if (params.get("debug") === "1") window.__obRenderer = state.renderer;

    window.OBAudioTap.onRemoteAudio(function (stream) {
      try {
        ensureAudio();
        state.renderer.attachStream(stream);
      } catch (e) { console.error("[avatar] could not read agent audio", e); }
    });

    try {
      state.run = await api("/api/public/runs", runBody());
    } catch (e) {
      if (e.status === 403) return fail(e.message);
      state.run = null; // the conversation still works without tracking
    }

    if (!info.widget) {
      setStatus("The voice agent isn't set up for this link yet.");
      $("start-label").textContent = "Not available";
      return;
    }
    try {
      state.widget = await loadWidget(info.widget, state.run ? contextFor(state.run) : { play: slug });
      wireWidget(state.widget);
      // Everything is downloaded and the agent is loaded: only now can the viewer start
      $("start-label").textContent = "Tap to start";
      $("start").disabled = false;
    } catch (e) {
      setStatus(e.message);
      $("start-label").textContent = "Not available";
    }
  }

  $("start").addEventListener("click", onStart);
  $("end").addEventListener("click", function () {
    try { if (state.widget) state.widget.end(); } catch (e) { /* ignore */ }
    finish(state.connected ? (Date.now() - state.connectedAt) / 1000 : null);
  });
  window.addEventListener("pagehide", function () {
    if (state.run && !state.ended && state.connected) {
      state.ended = true;
      sendEvent("ended", { duration_seconds: (Date.now() - state.connectedAt) / 1000 });
    }
  });
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible" && state.renderer) state.renderer.unlock();
  });

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
