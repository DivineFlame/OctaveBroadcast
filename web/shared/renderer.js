/*
 * OctaveBroadcast avatar renderer.
 *
 * Plays the idle/listening loops from an avatar pack and pastes mouth images from the pack onto them: matching
 * mouths chosen from the live sound while audio plays, and a closed, resting mouth in silence.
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

  var FADE_IN_MS = 120;        // the mouth image fades in once when the avatar first appears
  var BLEND_MS = 45;           // cross-fade between two mouth images
  var MIN_HOLD_MS = 60;        // shortest time a mouth image stays before the next one
  var SWITCH_MARGIN = 0.004;   // a new mouth image must fit clearly better, not just a little (less jitter)
  var OPEN_ATTACK_MS = 20;     // how fast the mouth opens (time constant)
  var OPEN_RELEASE_MS = 30;    // how fast it closes
  // Syllables: the mouth follows how far the voice is above its last dip, so it closes between syllables
  // instead of hovering half open through connected speech (tuned on recorded agent speech)
  var SYL_ATTACK_MS = 12, SYL_RELEASE_MS = 35;   // loudness envelope
  var SYL_DIP_MS = 160, SYL_PEAK_MS = 450;       // how fast the remembered dip and peak follow the voice
  var SYL_LEVEL_SHARE = 0.25;                    // the rest of the opening comes from the syllable contrast
  var PROCESS_LAG_MS = 60;     // the analysis window and smoothing already put the mouth about this far behind (measured)
  var WIDTH_MS = 90;           // how fast the lips spread or round
  var MAX_SYNC_DELAY_MS = 200; // the mouth waits for the speakers' delay, up to this much
  var OPEN_MAX_Q = 0.97;       // loudest syllables use the 97th-percentile opening, not the widest in the video
  var LOOP_XFADE_MS = 300;
  var LISTEN_AFTER_MS = 800;
  var HANGOVER_MS = 150;
  var STILL_AFTER_MS = 450;   // "speech" motion: pause the video this long after the voice stops
  // Voice-driven head motion (degrees / fraction of the frame height)
  var NOD_DEG = 1.3;          // a nod on a stressed word, at full loudness
  var NOD_GAP_MS = 380;       // at most one nod this often
  // Still posture: head movement (only the head moves; the neck bends, the shoulders stay)
  var DRIFT_DEG = 0.9;        // slow tilt, degrees
  var DRIFT_SHIFT = 0.012;    // slow side-to-side and up-down drift, in face heights
  var NOD_SHIFT = 0.03;       // how far a nod dips the head, in face heights
  var EDGE_ZOOM = 0.04;       // crop this much tighter so moving edges never show
  // Eyes: blinks and small glances
  var BLINK_MS = [55, 25, 85];          // closing, closed, opening
  var BLINK_GAP_MS = [2500, 5500];      // time between blinks (random in this range)
  var GLANCE_GAP_MS = [1400, 4000];     // time between glances
  var GLANCE_X = 0.06, GLANCE_Y = 0.02; // how far the eyes move, in eye widths
  var JAW_CHIN_MAX = 12;      // jaw glide: furthest a mouth image's chin is moved (patch pixels)
  var JAW_LIP_MAX = 3;        // and its lower lip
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
    // "still": one straight-on picture of the person, with nods and the mouth images (the default when the
    // avatar pack has one). "video": the idle, listening and speaking loops recorded from the video.
    this.posture = options.posture === "video" ? "video" : "still";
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
    this.f1Mean = 0.45;     // share of "open vowel" energy (first formant high) in speech
    this.f2Mean = 0.45;     // share of "spread lips" energy (second formant high)
    this.frMean = 0.12;     // share of hiss (s, sh, f)
    this.history = [];      // recent analyses, to line the mouth up with what the speakers are playing
    this.openS = 0;
    this.widthS = 0;
    this.syl = { env: 0, lo: 0, hi: 0.3 };   // syllable envelope, its recent dip and its recent peak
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
    this.eyes = { nextBlink: 1500, blinkAt: -1e9, double: false, gx: 0, gy: 0, tx: 0, ty: 0, nextGlance: 2000 };
    this.phase = Math.random() * 100;   // so two avatars on one page don't move in step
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
    var still = this.posture === "still" && m.still && m.still.src ? m.still : null;
    this.stillMode = !!still;
    var hasTalk = !still && !!(m.loops.talk && m.loops.talk.src);
    // A still posture needs only its picture and the mouth images: much less to download than the loops
    var loopFiles = still ? [] : [m.loops.idle.src, m.loops.listen.src].concat(hasTalk ? [m.loops.talk.src] : []);
    // Reprocessing an avatar rewrites these files under the same names, and browsers keep them for a day.
    // Tag each address with this pack's build time, so a rebuilt pack never mixes with cached old files
    // (old mouth images with new positions put mouths in the wrong place).
    var ver = m.created_at ? "?v=" + encodeURIComponent(m.created_at) : "";
    var files = [still ? still.src : m.poster].concat(m.sheets, loopFiles).map(function (n) { return base + n + ver; });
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
    var idle = null, listen = null, talk = null;
    if (!still) {
      idle = await loadVideo(urls[1 + nSheets]);
      listen = await loadVideo(urls[2 + nSheets]);
      // Packs made before the speaking loop existed use the idle loop while speaking
      talk = hasTalk ? await loadVideo(urls[3 + nSheets]) : null;
    }
    if (onProgress) onProgress(1);
    this.m = m;
    this.sheets = sheets;
    this.poster = poster;
    if (still) {
      // One picture for every state: the head stays straight and only nods
      var pose = { video: null, image: poster, info: { frames: 1, m: [still.m] }, mediaTime: null };
      this.loops = { idle: pose, listen: pose, talk: pose };
    } else {
      this.loops = {
        idle: { video: idle, info: m.loops.idle, mediaTime: null },
        listen: { video: listen, info: m.loops.listen, mediaTime: null },
      };
      this.loops.talk = talk ? { video: talk, info: m.loops.talk, mediaTime: null } : this.loops.idle;
    }
    this.mode = "talk";
    // Where supported, learn the exact timestamp of the frame on screen, so each mouth image is placed
    // with that frame's face position (currentTime can run a frame ahead of what is painted).
    (still ? [] : ["idle", "listen"].concat(talk ? ["talk"] : [])).forEach(function (k) {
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
    this.stillFace = still && still.face ? this._prepareFace(still.face) : null;
    // Jaw glide: packs that record where the lips and chin sit in each mouth image
    this.jaw = m.jaw && items.length && items[0].length >= 8 ? m.jaw : null;
    this._warp = { cur: null, prev: null };
    this.face = this._faceBox();
    this._resize();
    this._primeVideos();
    return this;
  };

  /** Decode the first frames of every loop now, so the face moves the moment the first word arrives. */
  AvatarRenderer.prototype._primeVideos = function () {
    if (this.motion === "always") return;          // they start playing straight away anyway
    this._loopKeys().forEach(function (k) {
      var v = this.loops[k].video;
      var p;
      try { p = v.play(); } catch (e) { return; }  // muted videos may play before any tap
      if (!p || !p.then) return;
      var self = this;
      p.then(function () {
        if (k === "talk" && self._moving) return;   // the voice already started: keep playing
        v.pause();
        try { v.currentTime = 0; } catch (e) { /* ignore */ }
      }, function () { /* not allowed before a tap: unlock() does it then */ });
    }, this);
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
    if (this.stillMode) return [];
    return this.loops.talk === this.loops.idle ? ["idle", "listen"] : ["idle", "listen", "talk"];
  };

  AvatarRenderer.prototype._setMoving = function (moving) {
    if (moving === this._moving || this.stillMode) return;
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
    this.analyser.fftSize = 1024;               // ~21 ms windows: syllables are caught as they happen
    this.analyser.smoothingTimeConstant = 0.1;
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

  /**
   * Read an <audio>/<video> element (test mode, welcome clip). The element keeps playing to the speakers,
   * through a gain node at el._obGain so it can be faded out.
   */
  AvatarRenderer.prototype.attachElement = function (el) {
    if (!this.audioCtx) throw new Error("Call useAudioContext() first");
    if (el._obSource) return el._obGain;
    var src = this.audioCtx.createMediaElementSource(el);
    var gain = this.audioCtx.createGain();
    src.connect(this.analyser);
    src.connect(gain);
    gain.connect(this.audioCtx.destination);
    el._obSource = src;
    el._obGain = gain;
    this.sources.push(src);
    return gain;
  };

  AvatarRenderer.prototype.setCallActive = function (active) {
    this.callActive = !!active;
  };

  // ------------------------------------------------------------------ audio analysis

  AvatarRenderer.prototype._analyse = function (now) {
    if (!this.analyser) return { speaking: false, voiced: false, level: 0, wide: 0.5, open: 1 };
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
    // Rough formant bands: the first formant (F1) rises as the jaw opens ("aa"); the second (F2) rises as the
    // lips spread ("ee") and falls as they round ("oo")
    var f1lo = band(200, 500), f1hi = band(550, 1100);
    var f2lo = band(800, 1500), f2hi = band(1800, 3200);
    var fric = band(3500, 8000);
    var db = 10 * Math.log10(speech);
    var dt = Math.min(Math.max(now - (this._anTs || now), 0), 100);
    this._anTs = now;

    // Background floor and recent peak (time-based, so the same at any screen refresh rate)
    if (db < this.floorDb) this.floorDb = db; else this.floorDb += 1.2 * dt / 1000;
    if (db > this.peakDb) this.peakDb = db; else this.peakDb -= 1.8 * dt / 1000;
    if (this.peakDb < this.floorDb + 20) this.peakDb = this.floorDb + 20;

    var voiced = db > this.floorDb + 12 && db > -85;
    if (voiced) this.lastVoiceAt = now;
    var speaking = now - this.lastVoiceAt < HANGOVER_MS;
    var level = Math.max(0, Math.min(1, (db - (this.floorDb + 8)) / Math.max(this.peakDb - this.floorDb - 8, 10)));
    var r1 = f1hi / (f1lo + f1hi + 1e-12);
    var r2 = f2hi / (f2lo + f2hi + 1e-12);
    var rf = fric / (speech + fric);
    if (voiced) {
      var k = 1 - Math.exp(-dt / 1500);       // adapt to this voice over a second or two
      this.f1Mean += (r1 - this.f1Mean) * k;
      this.f2Mean += (r2 - this.f2Mean) * k;
      this.frMean += (rf - this.frMean) * k;
    }
    // How open this sound is compared with the voice's average (0.35 = "ee"/"oo"/"s", 1.25 = "aa")
    var openVowel = r1 - this.f1Mean;
    var open = Math.max(0.55, Math.min(1.25, 0.85 + 1.8 * openVowel - 0.8 * Math.max(0, rf - this.frMean)));
    // How spread the lips are (0 = rounded "oo", 1 = spread "ee"). Open vowels ("aa") keep a neutral width:
    // their low second formant would otherwise read as rounding.
    var spread = 2.2 * (r2 - this.f2Mean) * (1 - Math.max(0, Math.min(0.85, openVowel * 4)));
    var wide = Math.max(0, Math.min(1, 0.5 + spread + 0.6 * (rf - this.frMean)));
    var result = { speaking: speaking, voiced: voiced, level: voiced ? level : 0, wide: wide, open: open, t: now };

    // The speakers play sound a little after it passes through here (more on Bluetooth). Show the mouth for
    // the sound being heard now, not the sound about to be heard.
    var ctx = this.audioCtx;
    var delay = Math.min(MAX_SYNC_DELAY_MS,
      Math.max(0, 1000 * ((ctx.outputLatency || 0) + (ctx.baseLatency || 0)) - PROCESS_LAG_MS));
    var h = this.history;
    h.push(result);
    while (h.length > 2 && h[1].t <= now - delay) h.shift();
    var out = delay > 4 ? h[0] : result;
    this.lastAnalysis = out;
    // Speaking/voice timing stays current, so the face starts and stops moving with the sound
    return { speaking: speaking, voiced: out.voiced, level: out.level, wide: out.wide, open: out.open };
  };

  // ------------------------------------------------------------------ choosing a mouth image

  AvatarRenderer.prototype._choose = function (now, a) {
    // Time-based smoothing, so the mouth moves the same on 60 Hz and 120 Hz screens and never jitters
    var dt = Math.min(Math.max(now - (this._chooseTs || now), 0), 100);
    this._chooseTs = now;
    // Syllable contrast: loudness above its recent dip, relative to its recent peak
    var s = this.syl;
    var lvl = a.voiced ? a.level : 0;
    s.env += (lvl - s.env) * (1 - Math.exp(-dt / (lvl > s.env ? SYL_ATTACK_MS : SYL_RELEASE_MS)));
    if (s.env < s.lo) s.lo = s.env; else s.lo += (s.env - s.lo) * (1 - Math.exp(-dt / SYL_DIP_MS));
    if (s.env > s.hi) s.hi = s.env; else s.hi += (s.env - s.hi) * (1 - Math.exp(-dt / SYL_PEAK_MS));
    var contrast = Math.max(0, Math.min(1, (s.env - s.lo) / Math.max(s.hi - s.lo, 0.12)));
    var drive = a.voiced ? SYL_LEVEL_SHARE * s.env + (1 - SYL_LEVEL_SHARE) * contrast : 0;
    var openness = Math.min(1, Math.pow(drive, 0.9) * a.open) * OPEN_MAX_Q;
    var targetOpen = drive > 0.02 ? interpQ(this.openQ, openness) : this.openQ[1];
    var targetWidth = a.voiced ? interpQ(this.widthQ, 0.15 + 0.7 * a.wide) : this.widthQ[10];
    var tau = targetOpen > this.openS ? OPEN_ATTACK_MS : OPEN_RELEASE_MS;
    this.openS += (targetOpen - this.openS) * (1 - Math.exp(-dt / tau));
    this.widthS += (targetWidth - this.widthS) * (1 - Math.exp(-dt / WIDTH_MS));

    var items = this.items;
    var curOpen = this.cur >= 0 ? items[this.cur][3] : this.openS;
    var best = -1, bestCost = Infinity, curCost = Infinity;
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      var dO = (it[3] - this.openS) / this.openRange;
      var dW = (it[4] - this.widthS) / this.widthRange;
      var dC = (it[3] - curOpen) / this.openRange;
      var c = dO * dO + 0.6 * dW * dW + 0.12 * dC * dC;
      if (c < bestCost) { bestCost = c; best = i; }
      if (i === this.cur) curCost = c;
    }
    if (this.cur < 0) {
      this.cur = best;
      this.curSince = now;
      return;
    }
    if (best !== this.cur && now - this.curSince >= MIN_HOLD_MS && curCost - bestCost > SWITCH_MARGIN &&
        bestCost < curCost * 0.8) {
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

    // The mouth image stays on all the time: a closed, resting mouth in silence, matching mouths while the voice
    // plays. The video underneath was recorded while talking, so its own mouth and jaw must never show through:
    // they move with the original recording's words, not the agent's.
    if (this.items && this.items.length) {
      this.patchAlpha = Math.min(1, this.patchAlpha + dt / FADE_IN_MS);
      this._choose(ts, a);
    }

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
      if (this.stillFace && this.headMotion) cropH = Math.min(cropH, fh) * (1 - EDGE_ZOOM);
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
    var ct = loop.video.currentTime;
    var mt = loop.mediaTime;
    // The frame callback's time is exact when it is fresh, but browsers call it rarely (or never) for videos
    // that aren't on the page, so it can be seconds old. A stale time puts the mouth where the face was
    // earlier: use it only when it is within a frame and a half of the playback position.
    var t = mt != null && Math.abs(ct - mt) < 1.5 / this.m.fps ? mt : ct;
    var i = Math.floor(t * this.m.fps + 0.001);
    return Math.max(0, Math.min(n - 1, i));
  };

  /** The face position (canonical -> frame) for the picture drawn for this loop right now. */
  AvatarRenderer.prototype._faceMatrix = function (loop) {
    if (loop.image) return loop.info.m[0];
    // Until the video has a frame to show, the poster is drawn instead: it is the idle loop's first frame
    if (loop.video.readyState < 2) return this.loops.idle.info.m[0];
    return loop.info.m[this._frameIndex(loop)];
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
    // Nods only: the head dips and returns on stressed words, with no side-to-side tilt or sway
    var dip = h.pitch * h.amount;
    // Pivot at the neck (lower middle of the picture); zoom in slightly so edges never show
    var px = this.canvas.width * 0.5, py = this.canvas.height * 0.9;
    var z = 1 + 0.012 * h.amount;
    var dy = dip / NOD_DEG * LIFT * this.canvas.height * 1.6;
    return [z, 0, 0, z, px - z * px, py - z * py + dy];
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
    if (loop.image) {
      ctx.drawImage(loop.image, 0, 0, v.fw, v.fh);
    } else if (loop.video.readyState >= 2) {
      ctx.drawImage(loop.video, 0, 0, v.fw, v.fh);
    } else {
      ctx.drawImage(this.poster, 0, 0, v.fw, v.fh);
    }
  };

  AvatarRenderer.prototype._drawItem = function (idx, alpha, slot) {
    if (idx < 0 || alpha <= 0.001) return;
    var it = this.items[idx];
    var p = this.m.patch;
    this.ctx.globalAlpha = alpha;
    var warped = this.jaw ? this._jawWarp(idx, slot) : null;
    if (warped) this.ctx.drawImage(warped, p.x0, p.y0, p.w, p.h);
    else this.ctx.drawImage(this.sheets[it[0]], it[1], it[2], p.w, p.h, p.x0, p.y0, p.w, p.h);
  };

  /**
   * Jaw glide. Each mouth image has its own chin and lower-lip height; switching images would move the jaw in
   * steps (and show two chins during the cross-fade). Instead, every image is stretched slightly so its chin
   * and lower lip sit where a smoothly moving jaw should be for the current opening: the upper part of the
   * image is untouched, the lip-to-chin and chin-to-neck bands are rescaled. Returns a canvas, or null.
   */
  AvatarRenderer.prototype._jawWarp = function (idx, slot) {
    var it = this.items[idx], p = this.m.patch, jaw = this.jaw;
    var ul = it[5], ll = it[6], ch = it[7], h = p.h;
    if (!(ul > 1 && ll > ul && ch > ll && ch < h - 4)) return null;
    var tLL = jaw.lower_lip[0] * this.openS + jaw.lower_lip[1];
    var tCH = jaw.chin[0] * this.openS + jaw.chin[1];
    // Move the chin all the way to the smooth jaw; the lower lip only part of the way (lip shapes stay real)
    var dLL = Math.max(-JAW_LIP_MAX, Math.min(JAW_LIP_MAX, 0.5 * (tLL - ll)));
    var dCH = Math.max(-JAW_CHIN_MAX, Math.min(JAW_CHIN_MAX, tCH - ch));
    var nLL = Math.max(ul + 1, ll + dLL);
    var nCH = Math.min(h - 4, Math.max(nLL + 2, ch + dCH));
    var w = this._warp[slot];
    var key = idx + ":" + Math.round(nLL * 4) + ":" + Math.round(nCH * 4);
    if (w && w.key === key) return w.canvas;
    if (!w) {
      var cv = document.createElement("canvas");
      cv.width = p.w;
      cv.height = h;
      w = this._warp[slot] = { canvas: cv, ctx: cv.getContext("2d"), key: "" };
    }
    w.key = key;
    var g = w.ctx, sh = this.sheets[it[0]], sx = it[1], sy = it[2];
    g.clearRect(0, 0, p.w, h);
    // Bands: [0, upper lip] as is, [upper lip, lower lip], [lower lip, chin], [chin, bottom]. Whole-pixel
    // edges on the destination, so the bands neither overlap nor leave a gap.
    var src = [0, ul, ll, ch, h];
    var dst = [0, Math.round(ul), Math.round(nLL), Math.round(nCH), h];
    for (var k = 0; k < 4; k++) {
      var s0 = src[k], s1 = src[k + 1], d0 = dst[k], d1 = dst[k + 1];
      if (s1 - s0 < 0.5 || d1 - d0 < 1) continue;
      g.drawImage(sh, sx, sy + s0, p.w, s1 - s0, 0, d0, p.w, d1 - d0);
    }
    return w.canvas;
  };

  AvatarRenderer.prototype._draw = function (ts) {
    var ctx = this.ctx;
    var v = this._view();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.globalAlpha = 1;
    ctx.fillStyle = "#000";
    ctx.fillRect(0, 0, this.canvas.width, this.canvas.height);
    if (this.stillFace) { this._drawStill(ts, v); return; }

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
      var t = this._faceMatrix(this.loops[loopKey]);
      this._place(hm,
        v.s * t[0], v.s * t[1], v.s * t[2], v.s * t[3],
        v.s * t[4] + v.ox, v.s * t[5] + v.oy
      );
      var blend = Math.min(1, (ts - this.blendStart) / BLEND_MS);
      if (this.prev >= 0 && blend < 1) {
        this._drawItem(this.prev, alpha, "prev");
        this._drawItem(this.cur, alpha * blend, "cur");
      } else {
        this._drawItem(this.cur, alpha, "cur");
      }
    }
    ctx.globalAlpha = 1;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
  };

  // ------------------------------------------------------------------ still posture: head and eyes

  AvatarRenderer.prototype._prepareFace = function (face) {
    var chin = face.chin, eyes = face.eyes || [];
    var mid = eyes.length === 2
      ? [(eyes[0].upper[0] + eyes[1].upper[0]) / 2, (eyes[0].upper[1] + eyes[1].upper[1]) / 2]
      : [chin[0], chin[1] - 200];
    var faceH = Math.max(chin[1] - mid[1], 20);
    var out = {
      chin: chin, faceH: faceH,
      pivot: [chin[0], chin[1] + 0.35 * faceH],   // the neck: the head turns around here
      bendTop: chin[1] + 0.05 * faceH,            // above this the picture moves with the head...
      bendBottom: chin[1] + 0.6 * faceH,          // ...below this it stays; in between the neck bends
      eyes: [],
    };
    eyes.forEach(function (e) {
      var x0 = Math.min(e.outer[0], e.inner[0]), x1 = Math.max(e.outer[0], e.inner[0]);
      var w = x1 - x0, lid = e.lower[1] - e.upper[1];
      // Skip eyes the tracker didn't place sensibly (blinks need a real eye opening)
      if (!(w > 6 && lid > 1 && e.brow[1] < e.upper[1])) return;
      var top = e.brow[1] + 0.45 * (e.upper[1] - e.brow[1]);
      var bottom = e.lower[1] + 0.7 * lid;
      var pad = 0.45 * w;
      out.eyes.push({
        x: Math.floor(x0 - pad), y: Math.floor(top), w: Math.ceil(w + 2 * pad), h: Math.ceil(bottom - top),
        width: w, upper: e.upper[1], lower: e.lower[1], cx: (x0 + x1) / 2, cy: (e.upper[1] + e.lower[1]) / 2,
        corners: [e.outer, e.inner], top: top, bottom: bottom,
        canvas: null, work: null, mask: null,
      });
    });
    return out;
  };

  /** Head pose for now: tilt (radians) and shift (frame pixels), from slow drift plus nods. */
  AvatarRenderer.prototype._headPose = function (ts) {
    var f = this.stillFace, h = this.head;
    if (!this.headMotion || !f) return { rot: 0, tx: 0, ty: 0 };
    var t = ts / 1000 + this.phase;
    var lively = 0.6 + 0.4 * (h ? h.amount : 0);            // a little more movement while speaking
    var tilt = DRIFT_DEG * (0.6 * Math.sin(t * 0.31) + 0.4 * Math.sin(t * 0.53 + 1.3)) * lively;
    var tx = DRIFT_SHIFT * f.faceH * (0.7 * Math.sin(t * 0.23 + 0.5) + 0.3 * Math.sin(t * 0.61)) * lively;
    var ty = 0.5 * DRIFT_SHIFT * f.faceH * Math.sin(t * 0.41 + 2.0) * lively;
    if (h) ty += (h.pitch * h.amount / NOD_DEG) * NOD_SHIFT * f.faceH;   // nods
    return { rot: tilt * Math.PI / 180, tx: tx, ty: ty };
  };

  /** The head transform scaled by w (0 = not moved, 1 = the whole head movement), in frame pixels. */
  function headMatrix(pose, pivot, w) {
    var r = pose.rot * w, c = Math.cos(r), s = Math.sin(r);
    var px = pivot[0], py = pivot[1];
    return [c, s, -s, c, px - c * px + s * py + pose.tx * w, py - s * px - c * py + pose.ty * w];
  }

  AvatarRenderer.prototype._drawStill = function (ts, v) {
    var ctx = this.ctx, f = this.stillFace, img = this.poster;
    var pose = this._headPose(ts);
    var self = this;
    var place = function (m) {   // view, then head movement m, then frame pixels
      ctx.setTransform(v.s, 0, 0, v.s, v.ox, v.oy);
      ctx.transform(m[0], m[1], m[2], m[3], m[4], m[5]);
    };
    var H = headMatrix(pose, f.pivot, 1);
    ctx.globalAlpha = 1;
    // Head and everything above the chin: one piece, moved with the head
    var yA = Math.max(0, Math.min(v.fh, Math.floor(f.bendTop)));
    var yB = Math.max(yA, Math.min(v.fh, Math.ceil(f.bendBottom)));
    if (yA > 0) { place(H); ctx.drawImage(img, 0, 0, v.fw, yA + 1, 0, 0, v.fw, yA + 1); }
    // The neck bends: thin bands moved a little less the lower they are (1 px overlap, so no gaps)
    var band = 6;
    for (var y = yA; y < yB; y += band) {
      var t = (y + band / 2 - yA) / Math.max(yB - yA, 1);
      var w = 1 - t * t * (3 - 2 * t);
      place(headMatrix(pose, f.pivot, w));
      var hgt = Math.min(band + 1, v.fh - y);
      ctx.drawImage(img, 0, y, v.fw, hgt, 0, y, v.fw, hgt);
    }
    // Shoulders and below stay where they are
    if (yB < v.fh) { place([1, 0, 0, 1, 0, 0]); ctx.drawImage(img, 0, yB, v.fw, v.fh - yB, 0, yB, v.fw, v.fh - yB); }

    // Eyes (blinks and glances) and the mouth move with the head
    this._drawEyes(ts, place, H);
    if (this.patchAlpha > 0.001 && this.cur >= 0) {
      var t2 = this._faceMatrix(this.loops.talk);
      place(H);
      ctx.transform(t2[0], t2[1], t2[2], t2[3], t2[4], t2[5]);
      var blend = Math.min(1, (ts - this.blendStart) / BLEND_MS);
      if (this.prev >= 0 && blend < 1) {
        self._drawItem(this.prev, this.patchAlpha, "prev");
        self._drawItem(this.cur, this.patchAlpha * blend, "cur");
      } else {
        self._drawItem(this.cur, this.patchAlpha, "cur");
      }
    }
    ctx.globalAlpha = 1;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
  };

  function rand(a, b) { return a + Math.random() * (b - a); }

  /** Blink amount 0..1 and glance offset (eye widths) for now. */
  AvatarRenderer.prototype._eyeState = function (ts) {
    var e = this.eyes;
    if (ts >= e.nextBlink) {
      e.blinkAt = ts;
      var total = BLINK_MS[0] + BLINK_MS[1] + BLINK_MS[2];
      // Now and then a double blink
      e.nextBlink = ts + (e.double ? total + 120 : rand(BLINK_GAP_MS[0], BLINK_GAP_MS[1]));
      e.double = !e.double && Math.random() < 0.15;
      if (e.double) e.nextBlink = ts + total + 120;
    }
    var dt = ts - e.blinkAt, blink = 0;
    if (dt < BLINK_MS[0]) blink = dt / BLINK_MS[0];
    else if (dt < BLINK_MS[0] + BLINK_MS[1]) blink = 1;
    else if (dt < BLINK_MS[0] + BLINK_MS[1] + BLINK_MS[2]) blink = 1 - (dt - BLINK_MS[0] - BLINK_MS[1]) / BLINK_MS[2];
    // Glances: quick small moves, mostly back to the viewer; steadier on the viewer while speaking
    if (ts >= e.nextGlance) {
      var look = this.speaking ? Math.random() < 0.35 : Math.random() < 0.6;
      e.tx = look ? rand(-1, 1) * GLANCE_X : 0;
      e.ty = look ? rand(-1, 0.6) * GLANCE_Y : 0;
      e.nextGlance = ts + rand(GLANCE_GAP_MS[0], GLANCE_GAP_MS[1]);
    }
    var k = 1 - Math.exp(-16 / 35);   // eyes jump quickly to a new spot (a saccade)
    e.gx += (e.tx - e.gx) * k;
    e.gy += (e.ty - e.gy) * k;
    return { blink: blink * blink * (3 - 2 * blink), gx: e.gx, gy: e.gy };
  };

  AvatarRenderer.prototype._drawEyes = function (ts, place, H) {
    var f = this.stillFace;
    if (!f.eyes.length || !this.headMotion) return;
    var st = this._eyeState(ts);
    if (st.blink < 0.01 && Math.abs(st.gx) < 0.004 && Math.abs(st.gy) < 0.004) return;   // eyes as in the picture
    var ctx = this.ctx, img = this.poster;
    place(H);
    for (var i = 0; i < f.eyes.length; i++) {
      var e = f.eyes[i];
      if (!e.canvas) this._eyeCanvases(e);
      // Held glances and open eyes don't change: rebuild the eye only when its state changes
      var key = st.blink.toFixed(2) + ":" + st.gx.toFixed(3) + ":" + st.gy.toFixed(3);
      if (e.key === key) { ctx.drawImage(e.canvas, e.x, e.y); continue; }
      e.key = key;
      var g = e.work.getContext("2d");
      // 1) The eye with its opening shifted a little (a glance), the shift fading out towards the lids
      g.globalCompositeOperation = "source-over";
      g.clearRect(0, 0, e.w, e.h);
      g.drawImage(img, e.x, e.y, e.w, e.h, 0, 0, e.w, e.h);
      if (Math.abs(st.gx) >= 0.004 || Math.abs(st.gy) >= 0.004) {
        var m = e.mask.getContext("2d");
        m.globalCompositeOperation = "source-over";
        m.clearRect(0, 0, e.w, e.h);
        m.drawImage(img, e.x - st.gx * e.width, e.y - st.gy * e.width, e.w, e.h, 0, 0, e.w, e.h);
        m.globalCompositeOperation = "destination-in";
        m.drawImage(e.opening, 0, 0);
        g.drawImage(e.mask, 0, 0);
      }
      // 2) The blink: the upper lid comes down over the opening
      var c = e.canvas.getContext("2d");
      c.globalCompositeOperation = "source-over";
      c.clearRect(0, 0, e.w, e.h);
      var top = 0, up = e.upper - e.y, lo = e.lower - e.y, close = up + st.blink * (lo - up);
      var rows = [[top, up, top, close], [up, lo, close, lo], [lo, e.h, lo, e.h]];
      for (var r = 0; r < rows.length; r++) {
        var s0 = rows[r][0], s1 = rows[r][1], d0 = rows[r][2], d1 = rows[r][3];
        if (s1 - s0 < 0.5 || d1 - d0 < 0.5) continue;
        c.drawImage(e.work, 0, s0, e.w, s1 - s0, 0, d0, e.w, d1 - d0);
      }
      // A closed eye shows its lash line
      if (st.blink > 0.5) {
        var a0 = e.corners[0], a1 = e.corners[1];
        var mx = (a0[0] + a1[0]) / 2 - e.x;
        c.globalCompositeOperation = "source-over";
        c.strokeStyle = "rgba(45,28,22," + (0.28 * (st.blink - 0.5) * 2).toFixed(3) + ")";
        c.lineWidth = Math.max(1, e.width * 0.03);
        c.lineCap = "round";
        c.beginPath();
        c.moveTo(a0[0] - e.x, a0[1] - e.y);
        c.quadraticCurveTo(mx, close + 0.25 * (lo - up), a1[0] - e.x, a1[1] - e.y);
        c.stroke();
      }
      // Only an eye-shaped area changes, fading into the face around it (no straight edges)
      c.globalCompositeOperation = "destination-in";
      c.drawImage(e.sides, 0, 0);
      ctx.drawImage(e.canvas, e.x, e.y);
    }
  };

  AvatarRenderer.prototype._eyeCanvases = function (e) {
    var make = function () { var c = document.createElement("canvas"); c.width = e.w; c.height = e.h; return c; };
    e.canvas = make(); e.work = make(); e.mask = make();
    // Soft oval over the eye opening (for glances)
    e.opening = make();
    var o = e.opening.getContext("2d");
    var rx = e.width * 0.55, ry = Math.max((e.lower - e.upper) * 0.75, 2);
    o.save();
    o.translate(e.cx - e.x, e.cy - e.y);
    o.scale(1, ry / rx);
    var grad = o.createRadialGradient(0, 0, 0, 0, 0, rx);
    grad.addColorStop(0, "rgba(0,0,0,1)");
    grad.addColorStop(0.7, "rgba(0,0,0,1)");
    grad.addColorStop(1, "rgba(0,0,0,0)");
    o.fillStyle = grad;
    o.fillRect(-rx, -rx, 2 * rx, 2 * rx);
    o.restore();
    // Eye-shaped soft area (for blinks): solid over the eye and its lids, fading out on the skin around it
    e.sides = make();
    var sgc = e.sides.getContext("2d");
    var ex = e.width * 0.78, ey = Math.max((e.bottom - e.top) / 2, 2);
    sgc.save();
    sgc.translate(e.cx - e.x, (e.top + e.bottom) / 2 - e.y);
    sgc.scale(1, ey / ex);
    var rg = sgc.createRadialGradient(0, 0, 0, 0, 0, ex);
    rg.addColorStop(0, "rgba(0,0,0,1)");
    rg.addColorStop(0.68, "rgba(0,0,0,1)");
    rg.addColorStop(1, "rgba(0,0,0,0)");
    sgc.fillStyle = rg;
    sgc.fillRect(-ex, -ex, 2 * ex, 2 * ex);
    sgc.restore();
  };

  window.AvatarRenderer = AvatarRenderer;
})();
