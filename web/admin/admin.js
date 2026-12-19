/* OctaveBroadcast admin app (no build step). */
(function () {
  "use strict";

  var app = document.getElementById("app");
  var timers = [];
  var previewRenderer = null;
  var previewCtx = null;

  // ------------------------------------------------------------------ helpers

  function h(tag, attrs) {
    var el = document.createElement(tag);
    attrs = attrs || {};
    Object.keys(attrs).forEach(function (k) {
      var v = attrs[k];
      if (v == null || v === false) return;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k.slice(0, 2) === "on") el.addEventListener(k.slice(2), v);
      else if (k === "value") el.value = v;
      else if (k === "checked") el.checked = !!v;
      else el.setAttribute(k, v === true ? "" : v);
    });
    for (var i = 2; i < arguments.length; i++) add(el, arguments[i]);
    return el;
  }
  function add(el, child) {
    if (child == null || child === false) return;
    if (Array.isArray(child)) return child.forEach(function (c) { add(el, c); });
    el.appendChild(typeof child === "string" || typeof child === "number" ? document.createTextNode(String(child)) : child);
  }
  function mount(node) { app.replaceChildren(node); }
  function toast(msg, bad) {
    var t = document.getElementById("toast");
    t.textContent = msg;
    t.className = "toast" + (bad ? " bad" : "");
    t.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { t.hidden = true; }, 3500);
  }
  function clearTimers() { timers.forEach(clearInterval); timers = []; }
  function fmtDate(iso) { return iso ? new Date(iso).toLocaleString() : ""; }
  function fmtDur(s) { if (s == null) return ""; s = Math.round(s); return Math.floor(s / 60) + "m " + (s % 60) + "s"; }
  function fmtMB(b) { return b ? (b / 1048576).toFixed(1) + " MB" : ""; }
  function plural(n, word) { return n + " " + word + (n === 1 ? "" : "s"); }
  function pill(status, label) { return h("span", { class: "pill " + status, text: label || status }); }
  function field(label, input, hint) { return h("div", null, h("label", { text: label }), input, hint ? h("p", { class: "hint", text: hint }) : null); }
  function copyBox(value) {
    var input = h("input", { type: "text", value: value, readonly: true });
    return h("div", { class: "copy" }, input, h("button", {
      type: "button", class: "secondary", text: "Copy",
      onclick: function () { input.select(); navigator.clipboard.writeText(value).then(function () { toast("Copied"); }); },
    }));
  }

  async function api(method, path, body) {
    var opts = { method: method, headers: {} };
    if (body instanceof FormData) opts.body = body;
    else if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    var res = await fetch(path, opts);
    if (res.status === 401 && path !== "/api/auth/login") { showLogin(); throw new Error("Please sign in"); }
    var data = null;
    try { data = await res.json(); } catch (e) { /* empty */ }
    if (!res.ok) {
      var d = data && data.detail;
      throw new Error(typeof d === "string" ? d : (Array.isArray(d) ? d.map(function (x) { return x.msg; }).join("; ") : "Request failed"));
    }
    return data;
  }

  // ------------------------------------------------------------------ workspaces (shared state)

  var spaces = [];
  var WS_KEY = "ob_workspace";

  function currentWs() {
    var id = "";
    try { id = localStorage.getItem(WS_KEY) || ""; } catch (e) { /* storage blocked */ }
    return spaces.some(function (w) { return w.id === id; }) ? id : "";
  }
  function setCurrentWs(id) {
    try { localStorage.setItem(WS_KEY, id || ""); } catch (e) { /* storage blocked */ }
    document.getElementById("ws-switch").value = id || "";
  }
  function wsById(id) { return spaces.filter(function (w) { return w.id === id; })[0] || null; }
  function wsQuery(prefix) {
    var id = currentWs();
    return id ? prefix + "workspace_id=" + encodeURIComponent(id) : "";
  }
  async function loadSpaces() {
    spaces = await api("GET", "/api/workspaces");
    var sel = document.getElementById("ws-switch");
    var cur = currentWs();
    sel.replaceChildren();
    add(sel, [h("option", { value: "", text: "All workspaces" })].concat(
      spaces.map(function (w) { return h("option", { value: w.id, text: w.name + (w.active ? "" : " (paused)") }); })));
    sel.value = cur;
    sel.hidden = spaces.length < 2 && !cur;
    return spaces;
  }
  // The workspace new items go into: the selected one, or the first if "All" is selected
  function defaultWs() { return currentWs() || (spaces[0] && spaces[0].id) || ""; }
  function wsSelect(selectedId, onchange) {
    var sel = h("select", { onchange: onchange }, spaces.map(function (w) {
      return h("option", { value: w.id, text: w.name, selected: w.id === selectedId });
    }));
    return sel;
  }
  function meter(label, used, limit, unit) {
    var pct = limit == null ? 0 : (limit === 0 ? 100 : Math.min(100, Math.round(100 * used / limit)));
    var cls = "meter" + (limit == null ? "" : (pct >= 100 ? " full" : (pct >= 80 ? " near" : "")));
    return h("div", { class: cls },
      h("div", { class: "row spread" }, h("span", { text: label }),
        h("span", { text: used + (unit || "") + " / " + (limit == null ? "no limit" : limit + (unit || "")) })),
      limit == null ? null : h("div", { class: "bar" }, h("div", { style: "width:" + pct + "%" })));
  }
  function usageBanner(ws) {
    if (!ws) return null;
    var u = ws.usage;
    if (!ws.active) return h("div", { class: "banner bad", text: ws.name + " is paused: its links show \"not available\" to viewers." });
    if (u.minutes_exhausted) return h("div", { class: "banner bad", text: ws.name + " has used all " + ws.monthly_minutes + " minutes for this month. Its links are offline until the 1st, or raise the limit on the Workspaces page." });
    if (ws.monthly_minutes != null && u.minutes_this_month >= 0.8 * ws.monthly_minutes)
      return h("div", { class: "banner", text: ws.name + " has used " + u.minutes_this_month + " of " + ws.monthly_minutes + " minutes this month." });
    return null;
  }

  function stopPreview() {
    if (previewRenderer) { previewRenderer.stop(); previewRenderer = null; }
  }

  // ------------------------------------------------------------------ routing

  function route() {
    clearTimers();
    stopPreview();
    var parts = (location.hash.replace(/^#\/?/, "") || "avatars").split("/");
    document.querySelectorAll("[data-nav]").forEach(function (a) {
      a.classList.toggle("active", a.dataset.nav === parts[0]);
    });
    var page = { avatars: parts[1] ? avatarDetail : avatarsPage,
                 plays: parts[2] === "script" ? scriptPage : (parts[1] ? playEdit : playsPage),
                 runs: runsPage, account: accountPage,
                 workspaces: parts[1] ? workspaceEdit : workspacesPage }[parts[0]] || avatarsPage;
    loadSpaces().then(function () { return page(parts[1]); }).catch(function (e) { if (e.message !== "Please sign in") toast(e.message, true); });
  }

  // ------------------------------------------------------------------ login / account

  function showLogin() {
    document.getElementById("topbar").hidden = true;
    clearTimers();
    var email = h("input", { type: "email", autocomplete: "username", required: true });
    var pass = h("input", { type: "password", autocomplete: "current-password", required: true });
    mount(h("div", { class: "card login" },
      h("h1", { text: "Sign in" }),
      h("form", {
        onsubmit: function (ev) {
          ev.preventDefault();
          api("POST", "/api/auth/login", { email: email.value, password: pass.value }).then(function () {
            document.getElementById("topbar").hidden = false;
            route();
          }).catch(function (e) { toast(e.message, true); });
        },
      }, field("Email", email), field("Password", pass), h("p", null, h("button", { type: "submit", text: "Sign in" })))));
  }

  async function accountPage() {
    var me = await api("GET", "/api/auth/me");
    var cur = h("input", { type: "password", autocomplete: "current-password" });
    var next = h("input", { type: "password", autocomplete: "new-password" });
    var teamWrap = h("div");
    var newEmail = h("input", { type: "email", autocomplete: "off" });
    var newPass = h("input", { type: "password", autocomplete: "new-password" });

    async function loadTeam() {
      var users = await api("GET", "/api/users");
      var table = h("table", null, h("tr", null, h("th", { text: "Email" }), h("th", { text: "Added" }), h("th")));
      users.forEach(function (u) {
        table.appendChild(h("tr", null, h("td", null, u.email, u.is_me ? h("span", { class: "hint", text: "  (you)" }) : null),
          h("td", { text: fmtDate(u.created_at) }),
          h("td", null, u.is_me ? null : h("button", { type: "button", class: "secondary", text: "Remove", onclick: function () {
            if (!confirm("Remove " + u.email + "? They will no longer be able to sign in.")) return;
            api("DELETE", "/api/users/" + u.id).then(function () { toast("Removed"); loadTeam(); })
              .catch(function (e) { toast(e.message, true); });
          } }))));
      });
      teamWrap.replaceChildren(table);
    }

    mount(h("div", null, h("h1", { text: "Account" }),
      h("div", { class: "card" }, h("p", null, "Signed in as ", h("b", { text: me.email })),
        h("form", {
          onsubmit: function (ev) {
            ev.preventDefault();
            api("POST", "/api/auth/password", { current_password: cur.value, new_password: next.value })
              .then(function () { toast("Password changed"); cur.value = next.value = ""; })
              .catch(function (e) { toast(e.message, true); });
          },
        }, h("h2", { text: "Change password" }), field("Current password", cur),
          field("New password", next, "At least 10 characters."), h("p", null, h("button", { type: "submit", text: "Save" })))),
      h("div", { class: "card" }, h("h2", { text: "Team" }),
        h("p", { class: "hint", text: "Everyone listed here has full admin access." }), teamWrap,
        h("form", {
          onsubmit: function (ev) {
            ev.preventDefault();
            api("POST", "/api/users", { email: newEmail.value, password: newPass.value }).then(function () {
              toast("Account added. Share the password with them securely.");
              newEmail.value = newPass.value = "";
              loadTeam();
            }).catch(function (e) { toast(e.message, true); });
          },
        }, h("div", { class: "grid" }, field("Email", newEmail), field("Temporary password", newPass, "At least 10 characters; they can change it after signing in.")),
          h("p", null, h("button", { type: "submit", text: "Add team member" }))))));
    await loadTeam();
  }

  // ------------------------------------------------------------------ avatars

  async function avatarsPage() {
    var consent = await api("GET", "/api/avatars/consent-text");
    var listWrap = h("div");

    async function refresh() {
      var list = await api("GET", "/api/avatars" + wsQuery("?"));
      var grid = h("div", { class: "grid" });
      list.forEach(function (a) {
        grid.appendChild(h("a", { class: "card", href: "#/avatars/" + a.id, style: "color:inherit;text-decoration:none" },
          a.poster_url ? h("img", { class: "thumb", src: a.poster_url, alt: "" }) : h("div", { class: "thumb" }),
          h("div", { class: "row spread", style: "margin-top:10px" }, h("b", { text: a.name }), pill(a.status)),
          currentWs() ? null : h("span", { class: "tag", text: a.workspace_name || "" }),
          a.status === "processing" || a.status === "queued"
            ? h("div", { class: "progress" }, h("div", { style: "width:" + a.progress + "%" })) : null,
          h("p", { class: "hint", text: a.message })));
      });
      listWrap.replaceChildren(list.length ? grid : h("p", { class: "hint", text: "No avatars yet. Upload your first video above." }));
    }

    mount(h("div", null, h("h1", { text: "Avatars" + (currentWs() ? " · " + wsById(currentWs()).name : "") }),
      usageBanner(wsById(currentWs())), uploadForm(consent.text), listWrap));
    await refresh();
    // Refresh only the list (never the form) while anything is processing
    timers.push(setInterval(function () { refresh().catch(function () { /* ignore */ }); }, 5000));
  }

  function uploadForm(consentText) {
    var name = h("input", { type: "text", placeholder: "e.g. Manoj – office", required: true });
    var who = h("input", { type: "text", placeholder: "Full name of the person in the video", required: true });
    var ok = h("input", { type: "checkbox" });
    var file = h("input", { type: "file", accept: "video/*", required: true });
    var limitNote = h("p", { class: "hint" });
    function showLimit() {
      var ws = wsById(wsSel.value);
      if (!ws || ws.max_avatars == null) { limitNote.textContent = ""; return; }
      limitNote.textContent = ws.usage.avatars + " of " + ws.max_avatars + " avatars used in " + ws.name + ".";
    }
    var wsSel = wsSelect(defaultWs(), showLimit);
    showLimit();
    var ranges = ["idle_start", "idle_end", "listen_start", "listen_end"].reduce(function (acc, k) {
      acc[k] = h("input", { type: "number", min: "0", step: "0.1", placeholder: "seconds" }); return acc;
    }, {});
    var bar = h("div", { style: "width:0%" });
    var progress = h("div", { class: "progress", hidden: true }, bar);
    var btn = h("button", { type: "submit", text: "Upload and process" });
    return h("form", {
      class: "card",
      onsubmit: function (ev) {
        ev.preventDefault();
        if (!ok.checked) return toast("Please confirm consent first", true);
        if (!file.files[0]) return toast("Choose a video file", true);
        var fd = new FormData();
        fd.append("name", name.value);
        fd.append("consent_name", who.value);
        fd.append("consent_confirmed", "true");
        fd.append("workspace_id", wsSel.value);
        Object.keys(ranges).forEach(function (k) { if (ranges[k].value !== "") fd.append(k, ranges[k].value); });
        fd.append("video", file.files[0]);
        var xhr = new XMLHttpRequest();
        xhr.open("POST", "/api/avatars");
        xhr.upload.onprogress = function (e) { if (e.lengthComputable) bar.style.width = Math.round(100 * e.loaded / e.total) + "%"; };
        xhr.onload = function () {
          btn.disabled = false;
          var data = {};
          try { data = JSON.parse(xhr.responseText); } catch (e) { /* ignore */ }
          if (xhr.status >= 200 && xhr.status < 300) { toast("Uploaded. Processing has started."); location.hash = "#/avatars/" + data.id; }
          else toast((data && data.detail) || "Upload failed", true);
        };
        xhr.onerror = function () { btn.disabled = false; toast("Upload failed. Check your connection.", true); };
        btn.disabled = true;
        progress.hidden = false;
        xhr.send(fd);
      },
    },
    h("h2", { text: "Upload a new video" }),
    h("p", { class: "hint", text: "3–5 minutes: about 4 minutes of natural talking, 30 seconds of silent listening with small nods, and 30 seconds of a calm idle pose. Face the camera, head mostly still, even front lighting, plain background, 720p or 1080p." }),
    spaces.length > 1 ? field("Workspace", wsSel) : null, limitNote,
    field("Avatar name", name), field("Person in the video", who),
    h("div", { class: "consent" }, h("label", { class: "checkbox" }, ok, h("span", { text: consentText }))),
    field("Video file", file),
    h("details", null, h("summary", { text: "Optional: choose the idle and listening loops yourself" }),
      h("p", { class: "hint", text: "Leave empty to choose them automatically. Each loop should be 2–20 seconds." }),
      h("div", { class: "grid" }, field("Idle loop start", ranges.idle_start), field("Idle loop end", ranges.idle_end),
        field("Listening loop start", ranges.listen_start), field("Listening loop end", ranges.listen_end))),
    progress, h("p", null, btn));
  }

  async function avatarDetail(id) {
    var a = await api("GET", "/api/avatars/" + id);
    var busy = a.status === "processing" || a.status === "queued";
    if (busy) timers.push(setInterval(function () { route(); }, 3000));
    var body = h("div", null,
      h("p", null, h("a", { href: "#/avatars", text: "← All avatars" })),
      h("div", { class: "row spread" }, h("h1", { text: a.name }), pill(a.status)),
      h("div", { class: "card" },
        busy ? h("div", { class: "progress" }, h("div", { style: "width:" + a.progress + "%" })) : null,
        h("p", { text: a.message }),
        h("p", { class: "hint" }, (a.workspace_name ? a.workspace_name + " · " : "") + "Uploaded " + fmtDate(a.created_at) + " · file " + a.source_filename +
          (a.duration_seconds ? " · " + Math.round(a.duration_seconds) + " s" : "") +
          (a.pack_bytes ? " · pack " + fmtMB(a.pack_bytes) : "") + " · consent by " + a.consent_name),
        h("div", { class: "row" },
          h("button", { type: "button", class: "secondary", disabled: busy || !a.source_kept,
                        title: a.source_kept ? "" : "The original video was deleted after processing", text: "Process again", onclick: function () {
            api("POST", "/api/avatars/" + id + "/reprocess").then(function () { toast("Processing again"); route(); })
              .catch(function (e) { toast(e.message, true); });
          } }),
          h("button", { type: "button", class: "danger", text: "Delete", onclick: function () {
            if (!confirm("Delete this avatar and its files? Plays using it will stop working.")) return;
            api("DELETE", "/api/avatars/" + id).then(function () { toast("Deleted"); location.hash = "#/avatars"; })
              .catch(function (e) { toast(e.message, true); });
          } }))));
    if (a.status === "ready") body.appendChild(previewCard(a));
    mount(body);
  }

  function previewCard(a) {
    var canvas = h("canvas");
    var audio = h("audio", { controls: true, playsinline: true, style: "width:100%" });
    var file = h("input", { type: "file", accept: "audio/*" });
    var msg = h("p", { class: "hint", text: "Loading the avatar…" });
    var state = h("p", { class: "hint" });
    var card = h("div", { class: "card" }, h("h2", { text: "Preview the lip-sync" }),
      h("div", { class: "preview" }, canvas, h("div", null,
        h("p", { text: "Choose an audio clip (for example a sample of your cloned voice) and play it. The mouth moves from the sound alone, exactly as it will with the Dograh agent." }),
        file, h("div", { style: "margin-top:10px" }, audio), msg, state,
        a.voice_sample_url ? h("p", null, h("a", { href: a.voice_sample_url, text: "Download a 15-second voice sample" }),
          " from your video, for voice cloning in Sarvam or ElevenLabs.") : null)));
    setTimeout(function () {
      var r = new window.AvatarRenderer(canvas, { onStateChange: function (s) { state.textContent = "State: " + s; } });
      previewRenderer = r;
      r.load(a.manifest_url).then(function () {
        if (previewRenderer !== r) return; // the user left this page
        r.start();
        msg.textContent = "Ready. Choose an audio file.";
      }).catch(function (e) { msg.textContent = e.message; });
      file.addEventListener("change", function () {
        var f = file.files[0];
        if (!f) return;
        if (!previewCtx) previewCtx = new (window.AudioContext || window.webkitAudioContext)();
        previewCtx.resume();
        r.useAudioContext(previewCtx);
        r.attachElement(audio);
        r.unlock();
        audio.src = URL.createObjectURL(f);
        audio.play();
      });
    }, 0);
    return card;
  }

  // ------------------------------------------------------------------ plays

  async function playsPage() {
    var plays = await api("GET", "/api/plays" + wsQuery("?"));
    var showWs = !currentWs() && spaces.length > 1;
    var cols = ["Play"].concat(showWs ? ["Workspace"] : [], ["Link", "Avatar", "Voice agent", "Status"]);
    var table = h("table", null, h("tr", null, cols.map(function (t) { return h("th", { text: t }); })));
    plays.forEach(function (p) {
      table.appendChild(h("tr", { class: "click", onclick: function () { location.hash = "#/plays/" + p.id; } },
        h("td", null, h("b", { text: p.name })), showWs ? h("td", { text: p.workspace_name || "" }) : null,
        h("td", null, h("code", { text: "/t/" + p.slug })),
        h("td", null, p.avatar_name ? [p.avatar_name, " ", pill(p.avatar_ready ? "ready" : "processing")] : "—"),
        h("td", { text: p.widget_configured ? "Connected" : "Not set" }),
        h("td", null, p.available ? pill("ready", "live") : pill("failed", !p.active ? "off" : (!p.workspace_active ? "workspace paused" : "minutes used up")))));
    });
    mount(h("div", null,
      h("div", { class: "row spread" }, h("h1", { text: "Plays & links" }),
        h("button", { type: "button", text: "New play", onclick: function () { location.hash = "#/plays/new"; } })),
      h("p", { class: "hint", text: "A play is one script: a Dograh agent shown with one avatar. Each play has its own link." }),
      usageBanner(wsById(currentWs())),
      h("div", { class: "card" }, plays.length ? table : h("p", { class: "hint", text: "No plays yet." }))));
  }

  async function playEdit(id) {
    var isNew = id === "new";
    var p = isNew ? { name: "", slug: "", title: "", avatar_id: null, active: true, widget_configured: false, workspace_id: defaultWs() }
                  : await api("GET", "/api/plays/" + id);
    var allAvatars = await api("GET", "/api/avatars");
    var wsSel = isNew ? wsSelect(p.workspace_id, function () { fillAvatars(); showLimit(); }) : null;
    var limitNote = h("p", { class: "hint" });
    function showLimit() {
      var ws = wsSel && wsById(wsSel.value);
      limitNote.textContent = ws && ws.max_plays != null ? ws.usage.plays + " of " + ws.max_plays + " plays used in " + ws.name + "." : "";
    }
    showLimit();
    var name = h("input", { type: "text", value: p.name, required: true });
    var slug = h("input", { type: "text", value: p.slug, required: true, pattern: "[a-z0-9\\-]+" });
    var title = h("input", { type: "text", value: p.title });
    var avatar = h("select");
    function fillAvatars() {
      var wsId = wsSel ? wsSel.value : p.workspace_id;
      var keep = avatar.value || p.avatar_id;
      var mine = allAvatars.filter(function (a) { return a.workspace_id === wsId; });
      avatar.replaceChildren(h("option", { value: "", text: mine.length ? "— choose an avatar —" : "— no avatars in this workspace yet —" }));
      add(avatar, mine.map(function (a) { return h("option", { value: a.id, text: a.name + (a.status === "ready" ? "" : " (" + a.status + ")"), selected: a.id === keep }); }));
    }
    fillAvatars();
    var snippet = h("textarea", { placeholder: p.widget_configured ? "Leave empty to keep the current widget settings" : "Paste the whole <!-- Dograh Widget --> code from Dograh → Configure Widget" });
    var origins = h("textarea", { placeholder: "https://www.octave-consultancy.com", style: "min-height:60px" });
    origins.value = (p.embed_origins || []).join("\n");
    var active = h("input", { type: "checkbox", checked: p.active });
    var slugTouched = !isNew;
    slug.addEventListener("input", function () { slugTouched = true; });
    name.addEventListener("input", function () {
      if (!slugTouched) slug.value = name.value.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 80);
    });
    var form = h("form", {
      class: "card",
      onsubmit: function (ev) {
        ev.preventDefault();
        var body = { name: name.value, slug: slug.value, title: title.value, avatar_id: avatar.value || null,
                     workspace_id: wsSel ? wsSel.value : p.workspace_id,
                     embed_snippet: snippet.value, embed_origins: origins.value, active: active.checked };
        (isNew ? api("POST", "/api/plays", body) : api("PUT", "/api/plays/" + id, body)).then(function (saved) {
          toast("Saved");
          location.hash = "#/plays/" + saved.id;
          if (!isNew) route();
        }).catch(function (e) { toast(e.message, true); });
      },
    },
    h("h2", { text: isNew ? "New play" : "Settings" }),
    isNew ? (spaces.length > 1 ? field("Workspace", wsSel) : null) : h("p", { class: "hint", text: "Workspace: " + (p.workspace_name || "") }),
    limitNote,
    field("Name", name), field("Link name (slug)", slug, "Lowercase letters, numbers and dashes. The link will be /t/" + (p.slug || "your-slug") + "."),
    field("Title shown on the talk page", title), field("Avatar", avatar),
    field("Dograh embed code", snippet, "In Dograh: open the agent → Configure Widget → enable embedding, add this site's domain to Allowed Domains, choose Widget Type: Voice and embed mode: Headless (Bring Your Own UI), then copy the code and paste it here."),
    field("Websites that may embed this play", origins, "Optional. One address per line, like https://www.example.com. Only these sites can show the avatar inside their pages."),
    h("label", { class: "checkbox" }, active, h("span", { text: "Active (link works)" })),
    h("p", { class: "row" }, h("button", { type: "submit", text: "Save" }),
      !isNew ? h("button", { type: "button", class: "danger", text: "Delete play", onclick: function () {
        if (!confirm("Delete this play and its viewing history?")) return;
        api("DELETE", "/api/plays/" + id).then(function () { toast("Deleted"); location.hash = "#/plays"; })
          .catch(function (e) { toast(e.message, true); });
      } }) : null));

    var page = h("div", null, h("p", null, h("a", { href: "#/plays", text: "← All plays" })),
      h("h1", { text: isNew ? "New play" : p.name }), form);
    if (!isNew) page.appendChild(scriptCard(p));
    if (!isNew) page.appendChild(introCard(p));
    if (!isNew) page.appendChild(adsCard(p));
    if (!isNew) page.appendChild(linkCard(p));
    if (!isNew) page.appendChild(embedCard(p));
    if (!isNew) page.appendChild(webhookCard());
    mount(page);
  }

  // ------------------------------------------------------------------ ads around the avatar

  var SIDE_INFO = {
    top: { label: "Top", hint: "Wide banner. Best: 1600 × 200 (8:1), e.g. 728 × 90 or 970 × 90." },
    bottom: { label: "Bottom", hint: "Wide banner. Best: 1600 × 200 (8:1), e.g. 728 × 90 or 970 × 90." },
    left: { label: "Left", hint: "Tall banner. Best: 400 × 1200 (1:3), e.g. 160 × 600. Not shown on phones." },
    right: { label: "Right", hint: "Tall banner. Best: 400 × 1200 (1:3), e.g. 160 × 600. Not shown on phones." },
  };

  // Welcome clip: plays the moment a viewer taps Start, while the voice call connects
  function introCard(p) {
    var wrap = h("div", { class: "card" });
    var data = null;
    function act(promise) {
      return promise.then(function (d) { data = d; render(); }).catch(function (e) { toast(e.message, true); render(); });
    }
    function render() {
      var file = h("input", { type: "file", accept: "audio/*,.mp3,.wav,.m4a,.ogg,.webm" });
      var upBtn = h("button", { type: "button", text: data.url ? "Replace" : "Upload", onclick: function () {
        if (!file.files[0]) return toast("Choose a recording first", true);
        var fd = new FormData();
        fd.append("file", file.files[0]);
        upBtn.disabled = true; upBtn.textContent = "Uploading…";
        act(api("POST", "/api/plays/" + p.id + "/intro", fd)).then(function () { toast("Welcome clip saved"); });
      } });
      wrap.replaceChildren(
        h("h2", { text: "Welcome clip", style: "margin-top:0" }),
        h("p", { class: "hint", text: "Starting a voice call takes several seconds. A short recording in the agent's voice " +
          "plays the moment a viewer taps Start, with the avatar's lips moving to it, and fades out when the agent " +
          "starts talking. Keep it to about 4–6 seconds, for example \"Namaste! I'm Ananya. Just a moment while I get " +
          "ready.\" Then the agent's script doesn't need to repeat the greeting." }),
        data.url
          ? h("div", { class: "row" },
              h("audio", { controls: true, src: data.url, preload: "none" }),
              h("span", { class: "hint", text: data.seconds.toFixed(1) + " seconds" }),
              h("button", { type: "button", class: "danger", text: "Remove", onclick: function () {
                if (confirm("Remove the welcome clip?")) act(api("DELETE", "/api/plays/" + p.id + "/intro")).then(function () { toast("Removed"); });
              } }))
          : h("p", { class: "hint", text: "No welcome clip: viewers wait silently while the call connects." }),
        h("div", { class: "row", style: "margin-top:8px" }, file, upBtn,
          h("span", { class: "hint", text: "MP3, WAV, M4A or OGG · up to 15 seconds are kept" })));
    }
    api("GET", "/api/plays/" + p.id + "/intro").then(function (d) { data = d; render(); })
      .catch(function (e) { wrap.replaceChildren(h("p", { class: "hint", text: e.message })); });
    return wrap;
  }

  function adsCard(p) {
    var wrap = h("div", { class: "card" });
    var data = null;
    function load() {
      api("GET", "/api/plays/" + p.id + "/ads").then(function (d) { data = d; render(); })
        .catch(function (e) { wrap.replaceChildren(h("p", { class: "hint", text: e.message })); });
    }
    function act(promise) {
      return promise.then(function (d) { data = d; render(); }).catch(function (e) { toast(e.message, true); });
    }
    function sideBlock(side) {
      var info = SIDE_INFO[side];
      var ads = data.ads.filter(function (a) { return a.side === side; });
      var file = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp,image/gif", style: "max-width:220px" });
      var link = h("input", { type: "text", placeholder: "Link (optional), e.g. https://example.com/offer", style: "flex:1;min-width:180px" });
      var upBtn = h("button", { type: "button", text: "Upload", onclick: function () {
        if (!file.files[0]) return toast("Choose an image or GIF first", true);
        var fd = new FormData();
        fd.append("side", side); fd.append("link_url", link.value); fd.append("file", file.files[0]);
        upBtn.disabled = true; upBtn.textContent = "Uploading…";
        act(api("POST", "/api/plays/" + p.id + "/ads", fd)).then(function () { toast("Ad added"); });
      } });
      var list = h("div", { class: "ad-list" }, ads.length ? ads.map(function (a, i) {
        var linkIn = h("input", { type: "text", value: a.link_url, placeholder: "No link", class: "ad-link" });
        return h("div", { class: "ad-row" + (a.active ? "" : " off") },
          h("img", { src: a.src, alt: "", class: "ad-thumb " + side }),
          h("div", { class: "ad-meta" },
            h("div", { class: "hint", text: (a.original_name || "image") + (a.animated ? " · animated" : "") + " · " +
              Math.round(a.bytes / 1024) + " KB · " + a.clicks + " click" + (a.clicks === 1 ? "" : "s") }),
            h("div", { class: "row" }, linkIn,
              h("button", { type: "button", class: "secondary", text: "Save link", onclick: function () {
                act(api("PATCH", "/api/plays/" + p.id + "/ads/" + a.id, { link_url: linkIn.value })).then(function () { toast("Saved"); });
              } }))),
          h("div", { class: "ad-actions" },
            h("button", { type: "button", class: "secondary", text: "↑", title: "Show earlier", disabled: i === 0, onclick: function () {
              act(api("POST", "/api/plays/" + p.id + "/ads/" + a.id + "/move", { direction: "up" }));
            } }),
            h("button", { type: "button", class: "secondary", text: "↓", title: "Show later", disabled: i === ads.length - 1, onclick: function () {
              act(api("POST", "/api/plays/" + p.id + "/ads/" + a.id + "/move", { direction: "down" }));
            } }),
            h("button", { type: "button", class: "secondary", text: a.active ? "Hide" : "Show", onclick: function () {
              act(api("PATCH", "/api/plays/" + p.id + "/ads/" + a.id, { active: !a.active }));
            } }),
            h("button", { type: "button", class: "danger", text: "Delete", onclick: function () {
              if (confirm("Delete this ad?")) act(api("DELETE", "/api/plays/" + p.id + "/ads/" + a.id));
            } })));
      }) : h("p", { class: "hint", text: "No ads on this side." }));
      return h("div", { class: "ad-side" },
        h("h3", { text: info.label + (ads.length ? " (" + ads.length + ")" : "") }),
        h("p", { class: "hint", text: info.hint + " Any size works: it is fitted automatically without cropping." }),
        list,
        ads.length < data.max_per_side ? h("div", { class: "row", style: "margin-top:8px" }, file, link, upBtn) : null);
    }
    function render() {
      var secs = h("input", { type: "number", min: "3", max: "120", value: String(data.rotate_seconds), style: "width:90px" });
      var onOff = h("input", { type: "checkbox", checked: data.enabled, onchange: function () {
        act(api("PUT", "/api/plays/" + p.id + "/ads/settings", { enabled: onOff.checked }))
          .then(function () { toast(onOff.checked ? "Ads are on" : "Ads are off: the avatar fills the screen"); });
      } });
      wrap.replaceChildren(
        h("div", { class: "row spread" }, h("h2", { text: "Ads around the avatar", style: "margin:0" }),
          h("label", { class: "switch" }, onOff, h("span", { text: data.enabled ? "On" : "Off" }))),
        data.enabled ? null : h("p", { class: "banner", text: "Ads are switched off for this play. Viewers see only the avatar, larger and centred. Your uploaded ads are kept." }),
        h("p", { class: "hint", text: "Images or GIFs shown on the four sides of the talk page, around the avatar. Phones show the top and bottom ads only. When a side has several ads they take turns." }),
        h("div", { class: "row" }, h("label", { text: "Change ads every", style: "margin:0" }), secs, h("span", { text: "seconds" }),
          h("button", { type: "button", class: "secondary", text: "Save", onclick: function () {
            act(api("PUT", "/api/plays/" + p.id + "/ads/settings", { rotate_seconds: parseInt(secs.value, 10) || 8 })).then(function () { toast("Saved"); });
          } })));
      add(wrap, ["top", "bottom", "left", "right"].map(sideBlock));
    }
    wrap.appendChild(h("p", { class: "hint", text: "Loading ads…" }));
    load();
    return wrap;
  }

  function scriptCard(p) {
    var status = h("p", { class: "hint", text: "Loading…" });
    api("GET", "/api/plays/" + p.id + "/script").then(function (s) {
      if (!s.saved) { status.textContent = "Not set up yet."; return; }
      var b = s.build;
      var errors = b.issues.filter(function (i) { return i.level === "error"; }).length;
      status.replaceChildren(plural(b.sections.length, "section") + " · " + plural(b.segment_count, "segment") + " · about " + fmtDur(b.total_seconds) +
        " of speech · ", errors ? h("b", { style: "color:var(--bad)", text: errors + " to fix" }) : "ready",
        s.dograh.workflow_id ? " · Dograh agent #" + s.dograh.workflow_id + (s.dograh.changed_since_sync ? " (changes not sent yet)" : "") : "");
    }).catch(function () { status.textContent = ""; });
    return h("div", { class: "card" }, h("div", { class: "row spread" }, h("h2", { text: "Script & knowledge base", style: "margin:0" }),
      h("button", { type: "button", text: "Open", onclick: function () { location.hash = "#/plays/" + p.id + "/script"; } })),
      h("p", { text: "Paste the script and FAQ. The app splits the script into numbered segments, checks them, and builds the Dograh prompts and workflow (or creates the agent in Dograh for you)." }),
      status);
  }

  // ------------------------------------------------------------------ script & knowledge base

  var SCRIPT_TEMPLATE = "# Section 1: Introduction\nSummary: Who I am and what this broadcast covers.\n\n" +
    "[1.1] Namaste, I'm ... Welcome to ...\n[1.2] Today I'll walk you through three things: ...\n" +
    "[1.3] Feel free to ask a question at any time. I'll answer and pick up where I left off.\n\n" +
    "# Section 2: The problem\nSummary: ...\n\n[2.1] ...\n";
  var FAQ_TEMPLATE = "# FACTS\nCompany: ...\nContact: phone ..., WhatsApp ..., email ...\nPricing: ...\nOffice hours: ...\n\n" +
    "# QUESTIONS\nQ: How much does it cost?\nA: Plans start at ... a month. I'll go through the plans in a moment.\nCovered in: Section 4\n\n" +
    "# DO NOT ANSWER\nTopic: Discounts or custom deals\nSay: Our team handles custom pricing. Leave your number and they'll call you today.\n";

  async function scriptPage(playId) {
    var s = await api("GET", "/api/plays/" + playId + "/script");
    var dirty = false;
    var persona = h("input", { type: "text", value: s.persona_name, placeholder: "e.g. Manoj" });
    var languages = h("select", null, [["both", "Hindi and English"], ["en", "English"], ["hi", "Hindi"]].map(function (o) {
      return h("option", { value: o[0], text: o[1], selected: s.languages === o[0] });
    }));
    var greeting = h("input", { type: "text", value: s.greeting, placeholder: s.default_greeting.replace("{persona}", s.persona_name || "your name") });
    var closing = h("input", { type: "text", value: s.closing, placeholder: s.default_closing });
    var script = h("textarea", { class: "tall", spellcheck: "false", placeholder: "Paste your script here, or click \"Insert template\"." });
    script.value = s.script_text;
    var faq = h("textarea", { class: "tall", spellcheck: "false", placeholder: "Facts, likely questions with short spoken answers, and topics not to answer." });
    faq.value = s.faq_text;
    var kbPrompt = h("input", { type: "radio", name: "kb", value: "prompt", checked: s.kb_mode !== "documents" });
    var kbDocs = h("input", { type: "radio", name: "kb", value: "documents", checked: s.kb_mode === "documents" });
    var docIds = h("textarea", { placeholder: "One Dograh document ID per line", style: "min-height:60px" });
    docIds.value = s.document_uuids;
    var docWrap = h("div", { hidden: s.kb_mode !== "documents" },
      field("Dograh document IDs", docIds, "Upload faq.txt (and any longer reference PDF) in Dograh → Files, then paste their IDs here. Every section gets them attached."));
    var saveState = h("span", { class: "hint" });
    var saveBtn = h("button", { type: "button", text: "Save" });
    var checkWrap = h("div");
    var dograhWrap = h("div");
    var outputsWrap = h("div");

    function body() {
      return { persona_name: persona.value, greeting: greeting.value, closing: closing.value, languages: languages.value,
               script_text: script.value, faq_text: faq.value, kb_mode: kbDocs.checked ? "documents" : "prompt",
               document_uuids: docIds.value };
    }
    function markDirty() { dirty = true; saveState.textContent = "Unsaved changes"; schedulePreview(); }
    [persona, greeting, closing, script, faq, docIds].forEach(function (el) { el.addEventListener("input", markDirty); });
    [languages, kbPrompt, kbDocs].forEach(function (el) {
      el.addEventListener("change", function () { docWrap.hidden = !kbDocs.checked; markDirty(); });
    });

    var previewTimer = null;
    function schedulePreview() {
      clearTimeout(previewTimer);
      previewTimer = setTimeout(function () {
        api("POST", "/api/plays/" + playId + "/script/preview", body()).then(renderBuild).catch(function (e) { toast(e.message, true); });
      }, 700);
    }

    function save() {
      saveBtn.disabled = true;
      return api("PUT", "/api/plays/" + playId + "/script", body()).then(function (saved) {
        s = saved; dirty = false; saveState.textContent = "Saved";
        renderBuild(saved.build); renderDograh();
      }).catch(function (e) { toast(e.message, true); }).finally(function () { saveBtn.disabled = false; });
    }
    saveBtn.addEventListener("click", save);

    function renderBuild(b) {
      if (!b) { checkWrap.replaceChildren(h("p", { class: "hint", text: "Paste a script to see how it will be split." })); outputsWrap.replaceChildren(); return; }
      var errors = b.issues.filter(function (i) { return i.level === "error"; });
      var warnings = b.issues.filter(function (i) { return i.level !== "error"; });
      var issueList = h("ul", { class: "issues" }, errors.concat(warnings).map(function (i) {
        return h("li", { class: i.level }, h("b", { text: i.where + ": " }), i.message);
      }));
      var sections = b.sections.map(function (sec) {
        return h("details", { class: "section" },
          h("summary", null, "Section " + sec.index + ": " + sec.title, h("span", { class: "hint", text: "  " + plural(sec.segments.length, "segment") + " · " + fmtDur(sec.seconds) })),
          sec.summary ? h("p", { class: "hint", text: "Summary: " + sec.summary }) : null,
          h("table", { class: "segments" }, sec.segments.map(function (g) {
            return h("tr", null, h("td", { class: "num", text: g.number }), h("td", { text: g.text }),
              h("td", { class: "num" + (g.words > 90 ? " over" : ""), text: g.words + " w" }));
          })));
      });
      checkWrap.replaceChildren(
        h("p", null, h("b", { text: plural(b.sections.length, "section") + ", " + plural(b.segment_count, "segment") }),
          ", about " + fmtDur(b.total_seconds) + " of speech · FAQ: " + plural(b.faq.questions, "question") + ", " + plural(b.faq.facts, "fact") + ", " +
          plural(b.faq.forbidden, "do-not-answer topic")),
        errors.length ? h("p", { class: "banner bad", text: errors.length + " thing" + (errors.length === 1 ? "" : "s") + " to fix before sending to Dograh." })
          : h("p", { class: "banner ok", text: "Ready for Dograh." + (warnings.length ? " " + warnings.length + " suggestion" + (warnings.length === 1 ? "" : "s") + " below." : "") }),
        b.issues.length ? issueList : null);
      add(checkWrap, sections);
      renderOutputs(b);
    }

    function copyArea(label, text) {
      var ta = h("textarea", { readonly: true, class: "mono", style: "min-height:120px" });
      ta.value = text;
      return h("details", null, h("summary", { text: label }), ta,
        h("p", null, h("button", { type: "button", class: "secondary", text: "Copy", onclick: function () {
          navigator.clipboard.writeText(text).then(function () { toast("Copied"); });
        } })));
    }

    function renderOutputs(b) {
      var o = b.outputs;
      outputsWrap.replaceChildren(h("div", { class: "card" }, h("h2", { text: "Prompts to paste by hand" }),
        h("p", { class: "hint", text: "Only needed if you build the agent in Dograh yourself. Put the Q&A rules in the Global node, each section in its own agent node (the first is the Start node, with the greeting), with \"Allow interruption\" on." }),
        copyArea("Greeting (Start node)", o.greeting), copyArea("Q&A rules (Global node)", o.global_prompt),
        o.section_prompts.map(function (sp) { return copyArea(sp.name, sp.prompt); }),
        copyArea("Closing node", o.closing_prompt),
        h("p", { class: "row" },
          h("a", { class: "btn secondary", href: s.saved ? "/api/plays/" + playId + "/script/faq.txt" : null, text: "Download faq.txt",
                   onclick: function (e) { if (dirty || !s.saved) { e.preventDefault(); toast("Save first", true); } } }),
          h("a", { class: "btn secondary", href: s.saved ? "/api/plays/" + playId + "/script/workflow.json" : null, text: "Download Dograh workflow (JSON)",
                   onclick: function (e) { if (dirty || !s.saved) { e.preventDefault(); toast("Save first", true); } } }))));
    }

    function renderDograh() {
      var d = s.dograh;
      var result = h("div");
      var pushBtn = h("button", { type: "button", text: d.workflow_id ? "Update agent #" + d.workflow_id + " in Dograh" : "Create agent in Dograh",
        disabled: !d.api_configured, onclick: function () {
          var go = function () {
            pushBtn.disabled = true; pushBtn.textContent = "Sending…";
            api("POST", "/api/plays/" + playId + "/script/dograh").then(function (r) {
              s = Object.assign(s, r); renderDograh();
              toast("Agent " + r.action + " in Dograh");
              var v = r.validation;
              dograhWrap.querySelector(".push-result").replaceChildren(v.is_valid
                ? h("p", { class: "banner ok", text: "Dograh checked the workflow: no problems." })
                : h("div", { class: "banner bad" }, "Dograh reported problems:", h("ul", null, v.errors.map(function (m) { return h("li", { text: m }); }))));
            }).catch(function (e) { toast(e.message, true); renderDograh(); });
          };
          if (dirty) save().then(go); else go();
        } });
      dograhWrap.replaceChildren(h("div", { class: "card" }, h("h2", { text: "Send to Dograh" }),
        d.api_configured
          ? h("p", null, "Creates the agent in your Dograh account (", h("code", { text: d.api_url }), ") with the greeting, Q&A rules, one node per section, interruptions on, and the results webhook already filled in.")
          : h("p", { class: "banner" }, "To send agents straight to Dograh, create an API key in Dograh (Settings → API Keys) and set ",
              h("code", { text: "DOGRAH_API_KEY" }), " (and ", h("code", { text: "DOGRAH_API_URL" }), " if you self-host Dograh) in Dokploy. Until then, download the workflow or paste the prompts below."),
        d.workflow_id ? h("p", null, "Linked to Dograh agent #" + d.workflow_id + " · last sent " + fmtDate(d.synced_at) + " · ",
          h("a", { href: d.dashboard_url, target: "_blank", rel: "noopener", text: "Open in Dograh" }),
          d.changed_since_sync ? h("b", { style: "color:var(--warn)", text: " · changes not sent yet" }) : null) : null,
        h("p", { class: "row" }, pushBtn, d.workflow_id ? h("button", { type: "button", class: "secondary", text: "Unlink", onclick: function () {
          if (!confirm("Unlink Dograh agent #" + d.workflow_id + "? It stays in Dograh; the next send creates a new agent.")) return;
          api("DELETE", "/api/plays/" + playId + "/script/dograh").then(function (r) { s = Object.assign(s, r); renderDograh(); });
        } }) : null),
        h("div", { class: "push-result" }),
        d.workflow_id ? h("p", { class: "hint", text: "Updating replaces this agent's nodes and prompts with the ones generated here, so make script changes in this app rather than in Dograh's builder. Voice, model and widget settings in Dograh are left as they are." }) : null,
        h("details", null, h("summary", { text: "After the agent exists: connect it to this play" }),
          h("ol", null,
            h("li", { text: "In Dograh, open the agent and set the voice (your Sarvam or ElevenLabs clone), speech-to-text and the LLM." }),
            h("li", { text: "Open Configure Widget: enable it, add this site's domain to Allowed Domains, Widget Type: Voice, embed mode: Headless." }),
            h("li", null, "Copy the embed code and paste it into this play's settings (", h("a", { href: "#/plays/" + playId, text: "back to the play" }), ")."),
            h("li", { text: "Open the play's link and test, using the checklist in DOGRAH_SETUP.md." })))));
    }

    mount(h("div", { class: "wide" },
      h("p", null, h("a", { href: "#/plays/" + playId, text: "← " + s.play_name })),
      h("div", { class: "row spread" }, h("h1", { text: "Script & knowledge base" }), h("span", { class: "row" }, saveState, saveBtn)),
      h("div", { class: "split" },
        h("div", null,
          h("div", { class: "card" }, h("h2", { text: "Presenter" }),
            h("div", { class: "grid" }, field("Avatar speaks as", persona), field("Languages", languages)),
            field("Greeting", greeting, "Spoken first. Keep \"AI avatar\" in it. {{initial_context.name}} is the viewer's name from a personal link."),
            field("Closing line", closing)),
          h("div", { class: "card" }, h("div", { class: "row spread" }, h("h2", { text: "Script", style: "margin:0" }),
              h("button", { type: "button", class: "secondary", text: "Insert template", onclick: function () {
                if (script.value.trim() && !confirm("Replace the current script with the template?")) return;
                script.value = SCRIPT_TEMPLATE; markDirty();
              } })),
            h("p", { class: "hint", text: "Start each section with a # heading and a Summary: line. Mark segments [1.1], [1.2]… or just write paragraphs and the app splits them into 2–4 sentence segments. Write numbers as they should be spoken." }),
            script),
          h("div", { class: "card" }, h("div", { class: "row spread" }, h("h2", { text: "Knowledge base (FAQ)", style: "margin:0" }),
              h("button", { type: "button", class: "secondary", text: "Insert template", onclick: function () {
                if (faq.value.trim() && !confirm("Replace the current FAQ with the template?")) return;
                faq.value = FAQ_TEMPLATE; markDirty();
              } })),
            h("p", { class: "hint", text: "Answers are spoken: 1–3 sentences, no lists or links. \"Covered in: Section 4\" lets the avatar say it will explain later." }),
            faq,
            h("label", { text: "Where the FAQ goes" }),
            h("label", { class: "checkbox" }, kbPrompt, h("span", { text: "In the prompt (simplest; fine for FAQs up to a few pages)" })),
            h("label", { class: "checkbox" }, kbDocs, h("span", { text: "Dograh documents (for long material; upload in Dograh first)" })),
            docWrap)),
        h("div", null, h("div", { class: "card sticky" }, h("h2", { text: "Check" }), checkWrap), dograhWrap, outputsWrap))));
    renderBuild(s.build);
    renderDograh();
  }

  function qrBlock(p, url) {
    var src = "/api/plays/" + p.id + "/qr.svg?url=" + encodeURIComponent(url);
    return h("div", { class: "qr" }, h("img", { src: src, alt: "QR code for " + url, width: "160", height: "160" }),
      h("a", { href: src + "&download=true", text: "Download QR code" }));
  }

  function linkCard(p) {
    var viewer = h("input", { type: "text", placeholder: "e.g. V1023 or a phone/CRM id" });
    var vname = h("input", { type: "text", placeholder: "Optional, used in the greeting" });
    var src = h("input", { type: "text", placeholder: "e.g. whatsapp, email, qr" });
    var out = h("div");
    return h("div", { class: "card" }, h("h2", { text: "Share links" }),
      h("div", { class: "row", style: "align-items:flex-start" },
        h("div", { style: "flex:1;min-width:240px" },
          h("p", null, "Main link: ", h("a", { href: p.url, target: "_blank", rel: "noopener", text: p.url })),
          h("p", { class: "hint" }, "Add ", h("code", { text: "?test=1" }), " to try the avatar with an audio file on any phone or PC.")),
        qrBlock(p, p.url)),
      h("div", { class: "grid" }, field("Viewer ID", viewer), field("Viewer name", vname), field("Source", src)),
      h("p", null, h("button", { type: "button", text: "Make personal link", onclick: function () {
        api("POST", "/api/plays/" + p.id + "/links", { viewer_id: viewer.value, name: vname.value, source: src.value })
          .then(function (r) {
            out.replaceChildren(copyBox(r.url), h("div", { style: "margin-top:10px" }, qrBlock(p, r.url)));
          }).catch(function (e) { toast(e.message, true); });
      } })), out,
      h("p", { class: "hint" }, "In Dograh prompts these are available as ", h("code", { text: "{{initial_context.name}}" }), ", ",
        h("code", { text: "{{initial_context.viewer_id}}" }), ", ", h("code", { text: "{{initial_context.source}}" }), " and ",
        h("code", { text: "{{initial_context.ob_run}}" }), " (this app's run id)."));
  }

  function embedCard(p) {
    var sites = p.embed_origins || [];
    return h("div", { class: "card" }, h("h2", { text: "Show the avatar on your websites" }),
      sites.length
        ? h("p", null, "Allowed sites: ", sites.join(", "))
        : h("p", { class: "hint", text: "Add your website addresses in Settings above first; other sites can't show this play." }),
      h("p", { text: "Paste this code into a page on those sites:" }),
      h("textarea", { readonly: true, style: "min-height:70px", value: p.embed_code }),
      h("p", null, h("button", { type: "button", class: "secondary", text: "Copy embed code", onclick: function () {
        navigator.clipboard.writeText(p.embed_code).then(function () { toast("Copied"); });
      } })),
      h("p", { class: "hint", text: "The page must use https. Visitors tap Start inside the frame, and their browser asks for the microphone as usual. Conversations from embeds show source \"website\" on the dashboard." }));
  }

  function webhookCard() {
    var base = location.origin;
    var payload = JSON.stringify({
      ob_run: "{{initial_context.ob_run}}", call_id: "{{workflow_run_id}}", viewer_id: "{{initial_context.viewer_id}}",
      disposition: "{{gathered_context.call_disposition}}", duration: "{{cost_info.call_duration_seconds}}",
      recording_url: "{{recording_url}}", transcript_url: "{{transcript_url}}",
    }, null, 2);
    return h("div", { class: "card" }, h("h2", { text: "Dograh webhook (results after each conversation)" }),
      h("p", { text: "In the Dograh agent, add a Webhook node that posts to this URL (replace the token with your DOGRAH_WEBHOOK_TOKEN):" }),
      copyBox(base + "/api/webhooks/dograh?token=YOUR_DOGRAH_WEBHOOK_TOKEN"),
      h("p", { text: "Use this JSON body. You can add any gathered_context fields you collect:" }), h("pre", { text: payload }));
  }

  // ------------------------------------------------------------------ dashboard

  function byPlayCard(data) {
    if (!data.plays.length) return null;
    var table = h("table", null, h("tr", null, ["Play", "Opened", "Started", "Start rate", "Connected", "Minutes", "Avg minutes"]
      .map(function (t) { return h("th", { text: t }); })));
    data.plays.forEach(function (r) {
      table.appendChild(h("tr", null, h("td", { text: r.play_name }), h("td", { text: r.opened }), h("td", { text: r.started }),
        h("td", { text: r.start_rate + "%" }), h("td", { text: r.connected }), h("td", { text: r.minutes }),
        h("td", { text: r.avg_minutes })));
    });
    return h("div", { class: "card" }, h("h2", { text: "By play (last " + data.window_days + " days)" }), table);
  }

  function unmatchedCard(items) {
    if (!items.length) return null;
    return h("div", { class: "card" }, h("details", null,
      h("summary", { text: items.length + " Dograh webhook" + (items.length === 1 ? "" : "s") + " not matched to a conversation" }),
      h("p", { class: "hint", text: "These are kept for 30 days and attached automatically if the matching conversation reports its Dograh run id. If this list keeps growing, check that the webhook body includes \"ob_run\": \"{{initial_context.ob_run}}\"." }),
      items.map(function (e) {
        return h("div", { style: "margin-top:10px" }, h("p", { class: "hint", text: fmtDate(e.received_at) + (e.workflow_run_id ? " · Dograh run " + e.workflow_run_id : "") }),
          h("pre", { text: JSON.stringify(e.payload, null, 2) }));
      })));
  }

  async function runsPage() {
    var wsId = currentWs();
    var ws = wsById(wsId);
    var plays = await api("GET", "/api/plays" + wsQuery("?"));
    var stats = await api("GET", "/api/runs/stats" + wsQuery("?"));
    var byPlay = await api("GET", "/api/runs/stats/by-play" + wsQuery("?"));
    var unmatched = await api("GET", "/api/runs/webhooks/unmatched");
    var playSel = h("select", null, h("option", { value: "", text: "All plays" }),
      plays.map(function (p) { return h("option", { value: p.id, text: p.name }); }));
    var statusSel = h("select", null, ["", "opened", "started", "connected", "ended", "failed"].map(function (s) {
      return h("option", { value: s, text: s || "Any status" });
    }));
    var q = h("input", { type: "text", placeholder: "Search viewer, name or source" });
    var tableWrap = h("div");
    var detail = h("div");
    var offset = 0;

    function filters() {
      var params = new URLSearchParams();
      if (wsId) params.set("workspace_id", wsId);
      if (playSel.value) params.set("play_id", playSel.value);
      if (statusSel.value) params.set("status", statusSel.value);
      if (q.value.trim()) params.set("q", q.value.trim());
      return params;
    }

    async function load() {
      var params = filters();
      params.set("limit", "50");
      params.set("offset", String(offset));
      var data = await api("GET", "/api/runs?" + params.toString());
      var table = h("table", null, h("tr", null, ["Opened", "Play", "Viewer", "Source", "Status", "Duration", "Outcome", ""].map(function (t) { return h("th", { text: t }); })));
      data.items.forEach(function (r) {
        table.appendChild(h("tr", { class: "click", onclick: function () { showRun(r.id); } },
          h("td", { text: fmtDate(r.opened_at) }),
          h("td", { text: (r.play_name || "") + (!wsId && spaces.length > 1 && r.workspace_name ? " · " + r.workspace_name : "") }),
          h("td", { text: [r.viewer_name, r.viewer_id].filter(Boolean).join(" · ") }), h("td", { text: r.source }),
          h("td", null, pill(r.status)), h("td", { text: fmtDur(r.duration_seconds) }), h("td", { text: r.disposition }),
          h("td", null, r.transcript_url ? h("a", { href: r.transcript_url, target: "_blank", rel: "noopener", text: "transcript", onclick: function (e) { e.stopPropagation(); } }) : null)));
      });
      var pager = h("div", { class: "row spread", style: "margin-top:10px" },
        h("span", { class: "hint", text: data.total + " runs" }),
        h("span", { class: "row" },
          h("button", { type: "button", class: "secondary", text: "Previous", disabled: offset === 0, onclick: function () { offset = Math.max(0, offset - 50); load(); } }),
          h("button", { type: "button", class: "secondary", text: "Next", disabled: offset + 50 >= data.total, onclick: function () { offset += 50; load(); } })));
      tableWrap.replaceChildren(data.items.length ? table : h("p", { class: "hint", text: "No runs match." }), pager);
    }

    async function showRun(id) {
      var r = await api("GET", "/api/runs/" + id);
      detail.replaceChildren(h("div", { class: "card" }, h("div", { class: "row spread" }, h("h2", { text: "Run " + r.id.slice(0, 8) }),
        h("button", { type: "button", class: "secondary", text: "Close", onclick: function () { detail.replaceChildren(); } })),
        h("p", null, pill(r.status), " ", r.play_name || "", " · ", [r.viewer_name, r.viewer_id].filter(Boolean).join(" · ") || "anonymous",
          r.source ? " · " + r.source : ""),
        h("p", { class: "hint" }, "Opened " + fmtDate(r.opened_at) + (r.connected_at ? " · connected " + fmtDate(r.connected_at) : "") +
          (r.ended_at ? " · ended " + fmtDate(r.ended_at) : "") + (r.workflow_run_id ? " · Dograh run " + r.workflow_run_id : "")),
        h("p", null, r.recording_url ? h("a", { href: r.recording_url, target: "_blank", rel: "noopener", text: "Recording" }) : null,
          r.recording_url && r.transcript_url ? " · " : "", r.transcript_url ? h("a", { href: r.transcript_url, target: "_blank", rel: "noopener", text: "Transcript" }) : null),
        r.webhook_payload ? h("pre", { text: JSON.stringify(r.webhook_payload, null, 2) }) : h("p", { class: "hint", text: "No webhook received yet." }),
        h("p", { class: "hint", text: r.user_agent || "" })));
      detail.scrollIntoView({ behavior: "smooth" });
    }

    [playSel, statusSel].forEach(function (el) { el.addEventListener("change", function () { offset = 0; load(); }); });
    q.addEventListener("keydown", function (e) { if (e.key === "Enter") { offset = 0; load(); } });

    var usageCard = ws ? h("div", { class: "card" }, h("h2", { text: ws.name + " this month" }),
      meter("Minutes talked", ws.usage.minutes_this_month, ws.monthly_minutes, " min"),
      meter("Plays", ws.usage.plays, ws.max_plays), meter("Avatars", ws.usage.avatars, ws.max_avatars),
      h("p", { class: "hint", text: "The month resets on the 1st. Minutes are counted when each conversation ends." })) : null;

    mount(h("div", null, h("h1", { text: "Dashboard" + (ws ? " · " + ws.name : "") }), usageBanner(ws), usageCard,
      h("div", { class: "stats" },
        h("div", { class: "stat" }, h("b", { text: stats.opened }), h("span", { text: "links opened (30 days)" })),
        h("div", { class: "stat" }, h("b", { text: stats.started }), h("span", { text: "conversations started" })),
        h("div", { class: "stat" }, h("b", { text: stats.connected }), h("span", { text: "connected" })),
        h("div", { class: "stat" }, h("b", { text: stats.minutes }), h("span", { text: "minutes talked (30 days)" }))),
      byPlayCard(byPlay),
      h("div", { class: "card" }, h("div", { class: "row" }, playSel, statusSel, q,
        h("button", { type: "button", class: "secondary", text: "Export CSV", onclick: function () {
          location.href = "/api/runs/export.csv?" + filters().toString();
        } })), tableWrap),
      detail, unmatchedCard(unmatched)));
    await load();
  }

  // ------------------------------------------------------------------ workspaces pages

  async function workspacesPage() {
    var list = h("div", { class: "grid" });
    spaces.forEach(function (w) {
      var u = w.usage;
      list.appendChild(h("div", { class: "card" },
        h("div", { class: "row spread" }, h("b", { text: w.name }),
          !w.active ? pill("failed", "paused") : (u.minutes_exhausted ? pill("failed", "minutes used up") : pill("ready", "active"))),
        w.contact_name || w.contact_email || w.contact_phone
          ? h("p", { class: "hint", text: [w.contact_name, w.contact_email, w.contact_phone].filter(Boolean).join(" · ") }) : null,
        meter("Minutes this month", u.minutes_this_month, w.monthly_minutes, " min"),
        meter("Plays", u.plays, w.max_plays), meter("Avatars", u.avatars, w.max_avatars),
        h("p", { class: "row" },
          h("button", { type: "button", class: "secondary", text: "Open", onclick: function () { setCurrentWs(w.id); location.hash = "#/plays"; } }),
          h("button", { type: "button", class: "secondary", text: "Edit", onclick: function () { location.hash = "#/workspaces/" + w.id; } }))));
    });
    mount(h("div", null,
      h("div", { class: "row spread" }, h("h1", { text: "Workspaces" }),
        h("button", { type: "button", text: "New workspace", onclick: function () { location.hash = "#/workspaces/new"; } })),
      h("p", { class: "hint", text: "Use one workspace per person or client. Each has its own avatars, plays, links and results, and its own limits. Your team sees every workspace; switch between them with the menu at the top." }),
      list));
  }

  async function workspaceEdit(id) {
    var isNew = id === "new";
    var w = isNew ? { name: "", contact_name: "", contact_email: "", contact_phone: "", notes: "", active: true,
                      max_avatars: null, max_plays: null, monthly_minutes: null } : await api("GET", "/api/workspaces/" + id);
    function num(v) { return h("input", { type: "number", min: "0", step: "1", placeholder: "No limit", value: v == null ? "" : String(v) }); }
    var name = h("input", { type: "text", value: w.name, required: true, placeholder: "e.g. Dr Sharma Clinic" });
    var cname = h("input", { type: "text", value: w.contact_name });
    var cemail = h("input", { type: "email", value: w.contact_email });
    var cphone = h("input", { type: "text", value: w.contact_phone });
    var notes = h("textarea", { style: "font-family:inherit;font-size:14px;min-height:60px" });
    notes.value = w.notes || "";
    var maxAv = num(w.max_avatars), maxPl = num(w.max_plays), mins = num(w.monthly_minutes);
    var active = h("input", { type: "checkbox", checked: w.active });
    function val(input) { return input.value === "" ? null : parseInt(input.value, 10); }

    var form = h("form", {
      class: "card",
      onsubmit: function (ev) {
        ev.preventDefault();
        var body = { name: name.value, contact_name: cname.value, contact_email: cemail.value, contact_phone: cphone.value,
                     notes: notes.value, active: active.checked, max_avatars: val(maxAv), max_plays: val(maxPl), monthly_minutes: val(mins) };
        (isNew ? api("POST", "/api/workspaces", body) : api("PUT", "/api/workspaces/" + id, body)).then(function (saved) {
          toast("Saved");
          if (isNew) setCurrentWs(saved.id);
          location.hash = "#/workspaces";
        }).catch(function (e) { toast(e.message, true); });
      },
    },
    field("Workspace name", name),
    h("div", { class: "grid" }, field("Contact person", cname), field("Contact email", cemail), field("Contact phone", cphone)),
    field("Notes", notes, "Only your team sees these."),
    h("h2", { text: "Limits", style: "margin-top:18px" }),
    h("p", { class: "hint", text: "Leave a box empty for no limit. When the monthly minutes are used up, this workspace's links show a friendly \"try again later\" message until the 1st of next month; a conversation already in progress is not cut off." }),
    h("div", { class: "grid" }, field("Avatars", maxAv), field("Plays", maxPl), field("Minutes per month", mins)),
    h("label", { class: "checkbox" }, active, h("span", { text: "Active (turn off to pause every link in this workspace)" })),
    h("p", { class: "row" }, h("button", { type: "submit", text: "Save" }),
      !isNew ? h("button", { type: "button", class: "danger", text: "Delete workspace", onclick: function () {
        if (!confirm("Delete the workspace \"" + w.name + "\"? This only works once its plays and avatars are deleted.")) return;
        api("DELETE", "/api/workspaces/" + id).then(function () {
          toast("Deleted");
          if (currentWs() === id) setCurrentWs("");
          location.hash = "#/workspaces";
        }).catch(function (e) { toast(e.message, true); });
      } }) : null));

    mount(h("div", null, h("p", null, h("a", { href: "#/workspaces", text: "← All workspaces" })),
      h("h1", { text: isNew ? "New workspace" : w.name }), form,
      !isNew ? h("div", { class: "card" }, h("h2", { text: "This month" }),
        meter("Minutes talked", w.usage.minutes_this_month, w.monthly_minutes, " min"),
        meter("Plays", w.usage.plays, w.max_plays), meter("Avatars", w.usage.avatars, w.max_avatars)) : null));
  }

  // ------------------------------------------------------------------ start

  document.getElementById("ws-switch").addEventListener("change", function (ev) {
    setCurrentWs(ev.target.value);
    var section = (location.hash.replace(/^#\/?/, "") || "avatars").split("/")[0];
    // Leave detail pages that belong to another workspace
    var target = (section === "avatars" || section === "plays") ? "#/" + section : location.hash;
    if (target !== location.hash) location.hash = target; // hashchange re-renders
    else route();
  });

  document.getElementById("logout").addEventListener("click", function () {
    api("POST", "/api/auth/logout").finally(showLogin);
  });
  window.addEventListener("hashchange", route);
  api("GET", "/api/auth/me").then(function () {
    document.getElementById("topbar").hidden = false;
    route();
  }).catch(function () { showLogin(); });
})();
