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
                connectedAt: 0, workflowRunId: null, blocked: "",
                intro: null, introPlaying: false, micTracks: [] };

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

  // ------------------------------------------------------------------ welcome clip while the call connects
  // Starting a call takes several seconds on the voice server. A short recording, already downloaded, plays
  // the moment the viewer taps Start (the avatar's lips follow it) and fades out at the agent's first words.
  // The viewer's microphone sends silence meanwhile, so the agent doesn't hear the clip as the viewer talking.

  function watchMicrophone() {
    var md = navigator.mediaDevices;
    if (!md || typeof md.getUserMedia !== "function" || md._obWrapped) return;
    var orig = md.getUserMedia.bind(md);
    md.getUserMedia = function (constraints) {
      return orig(constraints).then(function (stream) {
        var tracks = stream.getAudioTracks();
        state.micTracks = state.micTracks.concat(tracks);
        if (state.introPlaying) tracks.forEach(function (t) { t.enabled = false; });
        return stream;
      });
    };
    md._obWrapped = true;
  }

  function setMicrophone(on) {
    state.micTracks.forEach(function (t) { try { if (t.readyState === "live") t.enabled = on; } catch (e) { /* ignore */ } });
  }

  async function loadIntro(intro) {
    if (!intro || !intro.url) return null;
    try {
      var res = await fetch(intro.url);
      if (!res.ok) return null;
      var el = new Audio();
      el.preload = "auto";
      el.dataset.obIgnore = "1";
      el.src = URL.createObjectURL(await res.blob());   // fully downloaded: plays without waiting
      return el;
    } catch (e) {
      return null;  // the page works without it
    }
  }

  function playIntro() {
    var el = state.intro;
    if (!el || !state.renderer || !state.audioCtx) return;
    var gain;
    try { gain = state.renderer.attachElement(el); } catch (e) { return; }
    gain.gain.cancelScheduledValues(state.audioCtx.currentTime);
    gain.gain.setValueAtTime(1, state.audioCtx.currentTime);
    state.introPlaying = true;
    setMicrophone(false);
    el.onended = function () { stopIntro(); };
    try { el.currentTime = 0; } catch (e) { /* ignore */ }
    var p = el.play();
    if (p && p.catch) p.catch(function () { stopIntro(); });
  }

  function stopIntro() {
    if (!state.introPlaying) return;
    state.introPlaying = false;
    setMicrophone(true);
    var el = state.intro, gain = el && el._obGain;
    if (gain && state.audioCtx) {
      var now = state.audioCtx.currentTime;
      gain.gain.cancelScheduledValues(now);
      gain.gain.setValueAtTime(gain.gain.value, now);
      gain.gain.linearRampToValueAtTime(0, now + 0.25);
      setTimeout(function () { if (!state.introPlaying) el.pause(); }, 300);
    } else if (el) {
      el.pause();
    }
  }

  /** Fade the clip out as soon as the agent's voice is actually audible on this stream. */
  function stopIntroWhenAgentSpeaks(stream) {
    if (!state.introPlaying || !state.audioCtx) return;
    var an = state.audioCtx.createAnalyser();
    an.fftSize = 512;
    var src = state.audioCtx.createMediaStreamSource(stream);
    src.connect(an);
    var buf = new Float32Array(an.fftSize);
    var timer = setInterval(function () {
      if (!state.introPlaying) { clearInterval(timer); src.disconnect(); return; }
      an.getFloatTimeDomainData(buf);
      var e = 0;
      for (var i = 0; i < buf.length; i++) e += buf[i] * buf[i];
      if (Math.sqrt(e / buf.length) > 0.01) { clearInterval(timer); src.disconnect(); stopIntro(); }
    }, 20);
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
      else if (status === "failed") failedToConnect(text || "Could not connect. Please try again.");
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
      var msg = (err && err.message) || "The voice agent reported an error.";
      if (!state.connected && !state.ended) failedToConnect(msg); else setStatus(msg);
    });
  }

  // The call never connected (e.g. microphone blocked): go back to the Start button, keeping the reason
  function failedToConnect(message) {
    if (state.connected || state.ended) { setStatus(message); return; }
    try { if (state.widget) state.widget.end(); } catch (e) { /* ignore */ }
    finish(null, message);
  }

  function finish(seconds, message) {
    stopIntro();
    var already = state.ended;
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
    $("start-label").textContent = state.connected ? "Start again" : "Try again";
    // A late "call ended" event must not replace a more useful message already shown
    if (message || !already) setStatus(message || (state.connected ? "Thanks for talking with me." : "The call ended."));
  }

  function onStart() {
    if (!state.widget) return;
    if (state.blocked) { setStatus(state.blocked); $("start").disabled = true; return; }
    // Everything here runs inside the tap, which phones require for audio and the microphone
    ensureAudio();
    if (state.renderer) state.renderer.unlock();
    playIntro();
    if (state.ended) {
      // A new conversation (its run was opened when the previous one ended)
      state.ended = false;
      state.connected = false;
      state.workflowRunId = null;
    }
    try {
      state.widget.start();
    } catch (e) {
      stopIntro();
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
  // The avatar is a square in the middle of the screen. With ads it fills the middle of the ad frame; with
  // ads off it grows to (nearly) the full height or width of the screen.
  function fitAvatar() {
    var canvas = $("avatar");
    if (document.documentElement.classList.contains("size-full")) return;
    var cell = canvas.parentElement, view = cell.parentElement;
    var phone = window.matchMedia("(max-width: 700px)").matches;
    var noAds = document.documentElement.classList.contains("no-ads") || embedded;
    var side;
    if (phone) {
      side = Math.min(cell.clientWidth, cell.clientHeight);
    } else if (noAds) {
      side = Math.min(view.clientWidth, view.clientHeight) * 0.96;
    } else {
      // Middle row height, but leave the side columns at least a sixth of the width each
      side = Math.min(cell.clientHeight, view.clientWidth * 2 / 3);
    }
    side = Math.max(120, Math.floor(side));
    canvas.style.width = side + "px";
    canvas.style.height = side + "px";
  }

  // ------------------------------------------------------------------ ads around the avatar

  function setupAds(ads) {
    if (embedded || !ads || !ads.items || !ads.items.length) {
      document.documentElement.classList.add("no-ads");
      fitAvatar();
      return;
    }
    document.documentElement.classList.remove("no-ads");
    var every = Math.max(3, ads.rotate_seconds || 8) * 1000;
    ["top", "bottom", "left", "right"].forEach(function (side) {
      var items = ads.items.filter(function (a) { return a.side === side; });
      var slot = document.querySelector('.ad[data-side="' + side + '"]');
      if (!slot || !items.length) return;
      var nodes = items.map(function (a, i) {
        var img = document.createElement("img");
        img.src = a.src;
        img.alt = "Advertisement";
        img.decoding = "async";
        if (i === 0) img.className = "on";
        var holder;
        if (a.link) {
          holder = document.createElement("a");
          holder.href = "/go/ad/" + encodeURIComponent(a.id);
          holder.target = "_blank";
          holder.rel = "noopener sponsored";
        } else {
          holder = document.createElement("div");
          holder.className = "slide";
        }
        holder.style.pointerEvents = i === 0 ? "auto" : "none";
        holder.appendChild(img);
        slot.appendChild(holder);
        return { holder: holder, img: img };
      });
      if (nodes.length < 2) return;
      var cur = 0;
      setInterval(function () {
        if (document.hidden) return;
        var next = (cur + 1) % nodes.length;
        nodes[cur].img.classList.remove("on");
        nodes[cur].holder.style.pointerEvents = "none";
        nodes[next].img.classList.add("on");
        nodes[next].holder.style.pointerEvents = "auto";
        cur = next;
      }, every);
    });
    fitAvatar();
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
    setupAds(info.ads);
    window.addEventListener("resize", fitAvatar);

    if (!info.avatar_ready) return fail("This avatar is still being prepared. Please try again a little later.");
    try {
      state.renderer = new window.AvatarRenderer($("avatar"), {
        motion: params.get("motion") === "always" ? "always" : "speech",
        // Straight, still posture with nods by default; ?posture=video uses the recorded video loops
        posture: params.get("posture") === "video" ? "video" : "still",
        headMotion: params.get("headmotion") !== "0",
        centerFace: params.get("frame") !== "full",
      });
      $("start-label").textContent = "Getting ready…";
      await state.renderer.load(info.manifest_url, function (f) {
        var pct = Math.round(f * 100);
        $("loading").textContent = "Loading the avatar… " + pct + "%";
        $("start-label").textContent = "Getting ready… " + pct + "%";
      });
      state.renderer.start();
      fitAvatar();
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
        stopIntroWhenAgentSpeaks(stream);
      } catch (e) { console.error("[avatar] could not read agent audio", e); }
    });
    watchMicrophone();
    var introLoading = loadIntro(info.intro);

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
      state.intro = await introLoading;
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
