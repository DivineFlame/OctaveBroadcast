/*
 * OctaveBroadcast avatar renderer.
 *
 * Plays the idle/listening loops from an avatar pack and, while audio is playing, pastes
 * matching mouth images from the pack onto the idle loop, chosen from the live sound.
 *
 *   const r = new AvatarRenderer(canvas);
 *   await r.load("/media/avatars/<id>/pack/manifest.json");
 *   r.start();
 *   r.useAudioContext(ctx);  r.attachStream(mediaStream)   // or r.attachElement(audioEl)
 *   r.setCallActive(true);                                 // listening loop between replies
 *
 * Motion (options.motion):
 *   "speech" (default) - the speaking loop (head movement from the person's own talking) stays still until
 *                        the voice starts, plays while the voice is heard, and pauses when it stops.
 *   "always"           - the idle loop plays all the time, the speaking loop while talking, and the
 *                        listening loop between replies.
 *
 * Head motion (options.headMotion, default true): small nods on stressed words and a gentle sway while
 * speaking, generated from the voice and added on top of the video.
 */
(function () {
  "use strict";

  var FADE_IN_MS = 60;
  var FADE_OUT_MS = 140;
  var BLEND_MS = 110;          // cross-fade between two mouth images
  var MIN_HOLD_MS = 90;        // shortest time a mouth image stays before the next one
  var OPEN_ATTACK_MS = 45;     // how fast the mouth opens (time constant)
  var OPEN_RELEASE_MS = 85;    // how fast it closes
  var OPEN_MAX_Q = 0.9;        // loudest speech uses the 90th-percentile opening, not the widest in the video
  var LOOP_XFADE_MS = 300;
  var LISTEN_AFTER_MS = 800;
  var HANGOVER_MS = 150;
  var STILL_AFTER_MS = 450;   // "speech" motion: pause the video this long after the voice stops
  // Voice-driven head motion (degrees / fraction of the frame height)
  var NOD_DEG = 1.3;          // a nod on a stressed word, at full loudness
  var NOD_GAP_MS = 380;       // at most one nod this often
  var SWAY_DEG = 0.7;         // slow side-to-side tilt while speaking
  var LIFT = 0.006;           // how far the head dips with a nod (fraction of the frame height)

  function loadImage(src) {
    return new Promise(function (resolve, reject) {
      var img = new Image();
      img.crossOrigin = "anonymous";
      img.decoding = "async";
      img.onload = function () { resolve(img); };
      img.onerror = function () { reject(new Error("Could not load " + src)); };
      img.src = src;
    });
  }

  // Download a file completely (so playback never waits on the network) and report bytes as they arrive
  async function fetchBlob(url, onBytes) {
    var res = await fetch(url);
    if (!res.ok) throw new Error("Could not load " + url);
    if (!res.body || !res.body.getReader) {
      var b = await res.blob();
      onBytes(b.size);
      return b;
    }
    var reader = res.body.getReader();
    var chunks = [];
    for (;;) {
      var r = await reader.read();
      if (r.done) break;
      chunks.push(r.value);
      onBytes(r.value.byteLength);
    }
    return new Blob(chunks, { type: res.headers.get("Content-Type") || "" });
  }

  async function contentLength(url) {
    try {
      var res = await fetch(url, { method: "HEAD" });
      return parseInt(res.headers.get("Content-Length") || "0", 10) || 0;
    } catch (e) {
      return 0;
    }
  }

  function loadVideo(src) {
    return new Promise(function (resolve, reject) {
      var v = document.createElement("video");
      v.muted = true;
      v.defaultMuted = true;
      v.loop = true;
      v.playsInline = true;
      v.setAttribute("playsinline", "");
      v.setAttribute("webkit-playsinline", "");
      v.setAttribute("muted", "");
      v.preload = "auto";
      v.crossOrigin = "anonymous";
      v.dataset.obIgnore = "1";
      var done = false;
      var timer = setTimeout(function () { if (!done) { done = true; resolve(v); } }, 15000);
      v.addEventListener("loadeddata", function () {
        if (!done) { done = true; clearTimeout(timer); resolve(v); }
      }, { once: true });
      v.addEventListener("error", function () {
        if (!done) { done = true; clearTimeout(timer); reject(new Error("Could not load " + src)); }
      }, { once: true });
      v.src = src;
      v.load();
    });
  }

  function interpQ(q, t) {
    // q: 21 quantiles (0,5,...,100%); t in [0,1]
    var x = Math.max(0, Math.min(1, t)) * (q.length - 1);
    var i = Math.floor(x);
    if (i >= q.length - 1) return q[q.length - 1];
    return q[i] + (q[i + 1] - q[i]) * (x - i);
  }

  function AvatarRenderer(canvas, options) {
    options = options || {};
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d", { alpha: false });
    this.fit = options.fit || "cover";
    this.focusY = options.focusY != null ? options.focusY : 0.42; // keep the face a little above centre
    // Frame the picture around the face (head and shoulders, face centred) instead of showing the whole video
    this.centerFace = options.centerFace !== false;
    this.maxDpr = options.maxDpr || 2;
    this.onStateChange = options.onStateChange || null;
    this.motion = options.motion === "always" ? "always" : "speech";
    this.headMotion = options.headMotion !== false;
    this._moving = false;
    this.m = null;
    this.running = false;
    this.audioCtx = null;
    this.analyser = null;
    this.sources = [];
    this.trackIds = {};
    this.callActive = false;
    this._resetDynamics();
    var self = this;
    this._loop = function (ts) { self._frame(ts); };
    if (typeof ResizeObserver !== "undefined") {
      this._ro = new ResizeObserver(function () { self._resize(); });
      this._ro.observe(canvas);
    } else {
      window.addEventListener("resize", function () { self._resize(); });
    }
  }

  AvatarRenderer.prototype._resetDynamics = function () {
    this.floorDb = -60;
    this.peakDb = -20;
    this.hfMean = 0.15;
    this.lfMean = 0.45;
    this.openS = 0;
    this.widthS = 0;
    this.lastVoiceAt = -1e9;
    this.speaking = false;
    this.patchAlpha = 0;
    this.cur = -1;
    this.prev = -1;
    this.curSince = 0;
    this.blendStart = 0;
    this.mode = "talk";
    this.modeFrom = null;
    this.modeChangedAt = 0;
    this.lastTs = 0;
    this.head = { pitch: 0, pitchV: 0, roll: 0, rollV: 0, amount: 0, lastNod: -1e9, envFast: 0, envSlow: 0 };
  };

  /**
   * Load the avatar pack. Every file is downloaded in full before this resolves, so nothing buffers once the
   * conversation starts. onProgress(fraction 0..1) is called as bytes arrive.
   */
  AvatarRenderer.prototype.load = async function (manifestUrl, onProgress) {
    var base = manifestUrl.slice(0, manifestUrl.lastIndexOf("/") + 1);
    var res = await fetch(manifestUrl, { cache: "no-cache" });
    if (!res.ok) throw new Error("Avatar pack not found");
    var m = await res.json();
    var hasTalk = !!(m.loops.talk && m.loops.talk.src);
    var loopFiles = [m.loops.idle.src, m.loops.listen.src].concat(hasTalk ? [m.loops.talk.src] : []);
    var files = [m.poster].concat(m.sheets, loopFiles).map(function (n) { return base + n; });
    var sizes = await Promise.all(files.map(contentLength));
    var total = sizes.reduce(function (a, b) { return a + b; }, 0);
    var got = 0;
    var report = function (n) {
      got += n;
      if (onProgress && total > 0) onProgress(Math.min(1, got / total));
    };
    if (onProgress) onProgress(0);
    var blobs = await Promise.all(files.map(function (u) { return fetchBlob(u, report); }));
    this._objectUrls = blobs.map(function (b) { return URL.createObjectURL(b); });
    var urls = this._objectUrls;
    var nSheets = m.sheets.length;
    var poster = await loadImage(urls[0]);
    var sheets = await Promise.all(urls.slice(1, 1 + nSheets).map(loadImage));
    var idle = await loadVideo(urls[1 + nSheets]);
    var listen = await loadVideo(urls[2 + nSheets]);
    // Packs made before the speaking loop existed use the idle loop while speaking
    var talk = hasTalk ? await loadVideo(urls[3 + nSheets]) : null;
    if (onProgress) onProgress(1);
    this.m = m;
    this.sheets = sheets;
    this.poster = poster;
    this.loops = {
      idle: { video: idle, info: m.loops.idle, mediaTime: null },
      listen: { video: listen, info: m.loops.listen, mediaTime: null },
    };
    this.loops.talk = talk ? { video: talk, info: m.loops.talk, mediaTime: null } : this.loops.idle;
    this.mode = "talk";
    // Where supported, learn the exact timestamp of the frame on screen, so each mouth image is placed
    // with that frame's face position (currentTime can run a frame ahead of what is painted).
    ["idle", "listen"].concat(talk ? ["talk"] : []).forEach(function (k) {
      var loop = this.loops[k];
      var v = loop.video;
      if (typeof v.requestVideoFrameCallback !== "function") return;
      var onFrame = function (now, meta) {
        loop.mediaTime = meta.mediaTime;
        v.requestVideoFrameCallback(onFrame);
      };
      v.requestVideoFrameCallback(onFrame);
    }, this);
    var items = m.items;
    this.items = items;
    this.openQ = m.stats.open_q;
    this.widthQ = m.stats.width_q;
    this.openRange = Math.max(this.openQ[20] - this.openQ[0], 1e-3);
    this.widthRange = Math.max(this.widthQ[20] - this.widthQ[0], 1e-3);
    // Closed-mouth reference used when speech pauses
    this.openS = this.openQ[1];
    this.widthS = this.widthQ[10];
    this.face = this._faceBox();
    this._resize();
    return this;
  };

  AvatarRenderer.prototype._resize = function () {
    var dpr = Math.min(window.devicePixelRatio || 1, this.maxDpr);
    var w = Math.max(1, Math.round(this.canvas.clientWidth * dpr));
    var h = Math.max(1, Math.round(this.canvas.clientHeight * dpr));
    if (this.canvas.width !== w || this.canvas.height !== h) {
      this.canvas.width = w;
      this.canvas.height = h;
    }
  };

  AvatarRenderer.prototype.start = function () {
    if (!this.m || this.running) return;
    this.running = true;
    if (this.motion === "always") this._playVideos();
    requestAnimationFrame(this._loop);
  };

  AvatarRenderer.prototype._playVideos = function () {
    var self = this;
    this._loopKeys().forEach(function (k) {
      var p = self.loops[k].video.play();
      if (p && p.catch) p.catch(function () { /* retried on the next user gesture */ });
    });
  };

  /** Call from a tap/click handler on phones so videos and audio may start. */
  AvatarRenderer.prototype.unlock = function () {
    if (this.motion === "always") return this._playVideos();
    // "speech" motion: a play() inside the tap lets the page start the video later, when the voice begins
    // (needed on iPhones in Low Power Mode). Pause straight away unless the voice has already started.
    var self = this;
    this._loopKeys().forEach(function (k) {
      var v = self.loops[k].video;
      if (!v.paused) return;
      var p = v.play();
      var settle = function () { if (!(k === "talk" && self._moving)) v.pause(); };
      if (p && p.then) p.then(settle, function () { /* not allowed yet */ }); else settle();
    });
  };

  AvatarRenderer.prototype._loopKeys = function () {
    return this.loops.talk === this.loops.idle ? ["idle", "listen"] : ["idle", "listen", "talk"];
  };

  AvatarRenderer.prototype._setMoving = function (moving) {
    if (moving === this._moving) return;
    this._moving = moving;
    var v = this.loops.talk.video;
    if (moving) {
      var p = v.play();
      if (p && p.catch) p.catch(function () { /* retried on the next user gesture */ });
    } else {
      v.pause();
    }
  };

  AvatarRenderer.prototype.stop = function () { this.running = false; };

  AvatarRenderer.prototype.useAudioContext = function (ctx) {
    if (this.audioCtx === ctx) return;
    this.audioCtx = ctx;
    this.analyser = ctx.createAnalyser();
    this.analyser.fftSize = 2048;
    this.analyser.smoothingTimeConstant = 0.15;
    this.freq = new Float32Array(this.analyser.frequencyBinCount);
  };

  /** Read a MediaStream (e.g. the agent's WebRTC audio). Not routed to the speakers. */
  AvatarRenderer.prototype.attachStream = function (stream) {
    if (!this.audioCtx) throw new Error("Call useAudioContext() first");
    var tracks = stream.getAudioTracks();
    var fresh = tracks.filter(function (t) { return !this.trackIds[t.id]; }, this);
    if (fresh.length === 0) return;
    fresh.forEach(function (t) { this.trackIds[t.id] = true; }, this);
    var src = this.audioCtx.createMediaStreamSource(new MediaStream(fresh));
    src.connect(this.analyser);
    this.sources.push(src);
  };

  /** Read an <audio>/<video> element (preview mode). The element keeps playing to the speakers. */
  AvatarRenderer.prototype.attachElement = function (el) {
    if (!this.audioCtx) throw new Error("Call useAudioContext() first");
    if (el._obSource) return;
    var src = this.audioCtx.createMediaElementSource(el);
    src.connect(this.analyser);
    src.connect(this.audioCtx.destination);
    el._obSource = src;
    this.sources.push(src);
  };

  AvatarRenderer.prototype.setCallActive = function (active) {
    this.callActive = !!active;
  };

  // ------------------------------------------------------------------ audio analysis

  AvatarRenderer.prototype._analyse = function (now) {
    if (!this.analyser) return { speaking: false, level: 0, wide: 0.5 };
    this.analyser.getFloatFrequencyData(this.freq);
    var sr = this.audioCtx.sampleRate;
    var binHz = sr / this.analyser.fftSize;
    var f = this.freq;
    function band(lo, hi) {
      var a = Math.max(1, Math.floor(lo / binHz)), b = Math.min(f.length - 1, Math.ceil(hi / binHz));
      var s = 0;
      for (var i = a; i <= b; i++) { var v = f[i]; if (v > -140) s += Math.pow(10, v / 10); }
      return s;
    }
    var speech = band(250, 3500) + 1e-12;
    var low = band(250, 900);
    var high = band(3500, 8000);
    var db = 10 * Math.log10(speech);

    // Track background floor and recent peak
    if (db < this.floorDb) this.floorDb = db; else this.floorDb += 0.02;
    if (db > this.peakDb) this.peakDb = db; else this.peakDb -= 0.03;
    if (this.peakDb < this.floorDb + 20) this.peakDb = this.floorDb + 20;

    var voiced = db > this.floorDb + 12 && db > -85;
    if (voiced) this.lastVoiceAt = now;
    var speaking = now - this.lastVoiceAt < HANGOVER_MS;
    var level = Math.max(0, Math.min(1, (db - (this.floorDb + 8)) / Math.max(this.peakDb - this.floorDb - 8, 10)));
    var hf = high / speech;
    var lf = low / speech;
    if (voiced) {
      this.hfMean += (hf - this.hfMean) * 0.02;
      this.lfMean += (lf - this.lfMean) * 0.02;
    }
    var wide = Math.max(0, Math.min(1, 0.5 + 2.0 * (hf - this.hfMean) - 1.5 * (lf - this.lfMean)));
    return { speaking: speaking, voiced: voiced, level: voiced ? level : 0, wide: wide };
  };

  // ------------------------------------------------------------------ choosing a mouth image

  AvatarRenderer.prototype._choose = function (now, a) {
    var targetOpen = a.voiced ? interpQ(this.openQ, Math.pow(a.level, 0.8) * OPEN_MAX_Q) : this.openQ[1];
    var targetWidth = a.voiced ? interpQ(this.widthQ, 0.25 + 0.5 * a.wide) : this.widthQ[10];
    // Time-based smoothing, so the mouth moves the same on 60 Hz and 120 Hz screens and never jitters
    var dt = Math.min(Math.max(now - (this._chooseTs || now), 0), 100);
    this._chooseTs = now;
    var tau = targetOpen > this.openS ? OPEN_ATTACK_MS : OPEN_RELEASE_MS;
    this.openS += (targetOpen - this.openS) * (1 - Math.exp(-dt / tau));
    this.widthS += (targetWidth - this.widthS) * (1 - Math.exp(-dt / 140));

    var items = this.items;
    var curOpen = this.cur >= 0 ? items[this.cur][3] : this.openS;
    var best = -1, bestCost = Infinity, curCost = Infinity;
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      var dO = (it[3] - this.openS) / this.openRange;
      var dW = (it[4] - this.widthS) / this.widthRange;
      var dC = (it[3] - curOpen) / this.openRange;
      var c = dO * dO + 0.35 * dW * dW + 0.15 * dC * dC;
      if (c < bestCost) { bestCost = c; best = i; }
      if (i === this.cur) curCost = c;
    }
    if (this.cur < 0) {
      this.cur = best;
      this.curSince = now;
      return;
    }
    if (best !== this.cur && now - this.curSince >= MIN_HOLD_MS && bestCost < curCost * 0.85) {
      this.prev = this.cur;
      this.cur = best;
      this.curSince = now;
      this.blendStart = now;
    }
  };

  // ------------------------------------------------------------------ drawing

  AvatarRenderer.prototype._frame = function (ts) {
    if (!this.running) return;
    requestAnimationFrame(this._loop);
    var dt = this.lastTs ? Math.min(ts - this.lastTs, 100) : 16;
    this.lastTs = ts;
    var a = this._analyse(ts);
    this.speaking = a.speaking;

    // Which loop: idle while talking or outside a call, listening between replies ("always" motion only)
    var wantMode;
    if (this.motion === "speech") {
      wantMode = "talk";
      this._setMoving(a.speaking || ts - this.lastVoiceAt < STILL_AFTER_MS);
    } else {
      // "always": the speaking loop plays continuously; the listening loop between replies in a call
      wantMode = this.callActive && !a.speaking && ts - this.lastVoiceAt > LISTEN_AFTER_MS ? "listen" : "talk";
    }
    if (this.headMotion) this._updateHead(ts, dt, a);
    if (wantMode !== this.mode) {
      this.modeFrom = this.mode;
      this.mode = wantMode;
      this.modeChangedAt = ts;
    }

    // Mouth image fade in/out with speech
    var targetAlpha = a.speaking ? 1 : 0;
    var rate = dt / (targetAlpha > this.patchAlpha ? FADE_IN_MS : FADE_OUT_MS);
    this.patchAlpha += Math.max(-rate, Math.min(rate, targetAlpha - this.patchAlpha));
    if (this.patchAlpha > 0 || a.speaking) this._choose(ts, a);

    this._draw(ts);
    if (this.onStateChange) {
      var state = a.speaking ? "speaking" : this.mode;
      if (state !== this._lastState) { this._lastState = state; this.onStateChange(state); }
    }
  };

  /** Where the face is in the video: eye centre and eye-to-chin height (median over the speaking loop). */
  AvatarRenderer.prototype._faceBox = function () {
    var ms = this.loops.talk.info.m || [];
    if (!ms.length) return null;
    var p = this.m.patch, chinY = p.y0 + p.h;     // canonical: eyes centred at (0, 0), chin near the patch bottom
    var ex = [], ey = [], hs = [];
    for (var i = 0; i < ms.length; i += 3) {
      var t = ms[i];
      var eX = t[4], eY = t[5];                    // canonical (0,0) -> frame
      var cX = t[2] * chinY + t[4], cY = t[3] * chinY + t[5];
      ex.push(eX); ey.push(eY); hs.push(Math.hypot(cX - eX, cY - eY));
    }
    var med = function (a) { a = a.slice().sort(function (x, y) { return x - y; }); return a[a.length >> 1]; };
    return { x: med(ex), y: med(ey), h: med(hs) };
  };

  AvatarRenderer.prototype._view = function () {
    var cw = this.canvas.width, ch = this.canvas.height;
    var fw = this.m.frame.w, fh = this.m.frame.h;
    if (this.centerFace && this.face && this.face.h > 1) {
      // Head-and-shoulders crop with the canvas's shape: eyes 38% from the top, face centred left-right
      var f = this.face, aspect = cw / ch;
      var cropH = Math.max(f.h * 3.6, fh * 0.5);   // never zoom in so far that the video looks soft
      var cropW = cropH * aspect;
      // Keep the face centred: the crop may not run past the side nearest the face
      var maxW = 2 * Math.min(f.x, fw - f.x);
      if (cropW > maxW) { cropW = maxW; cropH = cropW / aspect; }
      if (cropH > fh) { cropH = fh; cropW = cropH * aspect; }
      if (cropW > fw) { cropW = fw; cropH = cropW / aspect; }
      var cx0 = Math.max(0, Math.min(fw - cropW, f.x - cropW / 2));
      var cy0 = Math.max(0, Math.min(fh - cropH, f.y - 0.38 * cropH));
      var sc = cw / cropW;
      return { s: sc, ox: -cx0 * sc, oy: -cy0 * sc, fw: fw, fh: fh, crop: true };
    }
    // Fill the screen (crop) unless the screen is much wider than the video, where cropping would cut the face
    var contain = this.fit === "contain" || (cw / ch) / (fw / fh) > 1.4;
    var s = contain ? Math.min(cw / fw, ch / fh) : Math.max(cw / fw, ch / fh);
    var ox = (cw - fw * s) / 2;
    var oy = (ch - fh * s) / 2;
    if (!contain && fh * s > ch) {
      // When cropping vertically, keep the face area (upper-middle) in view
      oy = Math.min(0, Math.max(ch - fh * s, ch / 2 - fh * s * this.focusY));
    }
    return { s: s, ox: ox, oy: oy, fw: fw, fh: fh };
  };

  AvatarRenderer.prototype._frameIndex = function (loop) {
    var n = loop.info.frames;
    var t = loop.mediaTime != null ? loop.mediaTime : loop.video.currentTime;
    var i = Math.floor(t * this.m.fps + 0.001);
    return Math.max(0, Math.min(n - 1, i));
  };

  // ------------------------------------------------------------------ head motion from the voice

  AvatarRenderer.prototype._updateHead = function (ts, dt, a) {
    var h = this.head;
    var sec = dt / 1000;
    // Loudness envelopes: a stressed word is a quick rise of the fast envelope over the slow one
    var lvl = a.voiced ? a.level : 0;
    h.envFast += (lvl - h.envFast) * (1 - Math.exp(-dt / 40));
    h.envSlow += (lvl - h.envSlow) * (1 - Math.exp(-dt / 350));
    // Motion fades in while speaking and out after the voice stops, so a still face stays still
    var target = a.speaking ? 1 : 0;
    h.amount += (target - h.amount) * (1 - Math.exp(-dt / (target ? 250 : 400)));
    if (a.speaking && h.envFast - h.envSlow > 0.18 && h.envFast > 0.45 && ts - h.lastNod > NOD_GAP_MS) {
      h.lastNod = ts;
      h.pitchV += NOD_DEG * 14 * Math.min(1, h.envFast);   // a downward nod (degrees per second)
      h.rollV += (Math.random() - 0.5) * NOD_DEG * 6;       // with a slight, varied tilt
    }
    // Springs pull the head back to rest (critically damped-ish: no wobble)
    var k = 60, c = 13;
    h.pitchV += (-k * h.pitch - c * h.pitchV) * sec;
    h.pitch += h.pitchV * sec;
    h.rollV += (-k * h.roll - c * h.rollV) * sec;
    h.roll += h.rollV * sec;
    h.pitch = Math.max(-2.5, Math.min(2.5, h.pitch));
    h.roll = Math.max(-2.5, Math.min(2.5, h.roll));
  };

  /** Extra transform (canvas pixels) that tilts and dips the whole picture around the neck. */
  AvatarRenderer.prototype._headMatrix = function (ts, v) {
    var h = this.head;
    if (!this.headMotion || !h || h.amount < 0.002) return null;
    var t = ts / 1000;
    var sway = SWAY_DEG * (0.6 * Math.sin(t * 0.83) + 0.4 * Math.sin(t * 1.37 + 1.1));
    var rollDeg = (h.roll + sway) * h.amount;
    var dip = h.pitch * h.amount;                       // nod: the head dips and returns
    var rad = rollDeg * Math.PI / 180;
    var cs = Math.cos(rad), sn = Math.sin(rad);
    // Pivot at the neck (lower middle of the picture); zoom in slightly so edges never show
    var px = this.canvas.width * 0.5, py = this.canvas.height * 0.9;
    var z = 1 + 0.012 * h.amount;
    var dy = dip / NOD_DEG * LIFT * this.canvas.height * 1.6;
    var a = z * cs, b = z * sn, c = -z * sn, d = z * cs;
    var e = px - a * px - c * py;
    var f = py - b * px - d * py + dy;
    return [a, b, c, d, e, f];
  };

  AvatarRenderer.prototype._place = function (hm, a, b, c, d, e, f) {
    var ctx = this.ctx;
    if (hm) {
      ctx.setTransform(hm[0], hm[1], hm[2], hm[3], hm[4], hm[5]);
      ctx.transform(a, b, c, d, e, f);
    } else {
      ctx.setTransform(a, b, c, d, e, f);
    }
  };

  AvatarRenderer.prototype._drawLoop = function (loop, v, alpha, hm) {
    var ctx = this.ctx;
    ctx.globalAlpha = alpha;
    this._place(hm, v.s, 0, 0, v.s, v.ox, v.oy);
    if (loop.video.readyState >= 2) {
      ctx.drawImage(loop.video, 0, 0, v.fw, v.fh);
    } else {
      ctx.drawImage(this.poster, 0, 0, v.fw, v.fh);
    }
  };

  AvatarRenderer.prototype._drawItem = function (idx, alpha) {
    if (idx < 0 || alpha <= 0.001) return;
    var it = this.items[idx];
    var p = this.m.patch;
    this.ctx.globalAlpha = alpha;
    this.ctx.drawImage(this.sheets[it[0]], it[1], it[2], p.w, p.h, p.x0, p.y0, p.w, p.h);
  };

  AvatarRenderer.prototype._draw = function (ts) {
    var ctx = this.ctx;
    var v = this._view();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.globalAlpha = 1;
    ctx.fillStyle = "#000";
    ctx.fillRect(0, 0, this.canvas.width, this.canvas.height);

    var hm = this._headMatrix(ts, v);
    var x = Math.min(1, (ts - this.modeChangedAt) / LOOP_XFADE_MS);
    if (this.modeFrom && x < 1) {
      this._drawLoop(this.loops[this.modeFrom], v, 1, hm);
      this._drawLoop(this.loops[this.mode], v, x, hm);
    } else {
      this._drawLoop(this.loops[this.mode], v, 1, hm);
    }

    // Mouth images go on the loop on screen (during a cross-fade, the one mostly showing)
    var loopKey = this.modeFrom && x < 0.5 ? this.modeFrom : this.mode;
    var alpha = this.patchAlpha;
    if (alpha > 0.001 && this.cur >= 0) {
      var loop = this.loops[loopKey];
      var t = loop.info.m[this._frameIndex(loop)];
      this._place(hm,
        v.s * t[0], v.s * t[1], v.s * t[2], v.s * t[3],
        v.s * t[4] + v.ox, v.s * t[5] + v.oy
      );
      var blend = Math.min(1, (ts - this.blendStart) / BLEND_MS);
      if (this.prev >= 0 && blend < 1) {
        this._drawItem(this.prev, alpha);
        this._drawItem(this.cur, alpha * blend);
      } else {
        this._drawItem(this.cur, alpha);
      }
    }
    ctx.globalAlpha = 1;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
  };

  window.AvatarRenderer = AvatarRenderer;
})();
