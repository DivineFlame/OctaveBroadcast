/* A stand-in for Dograh's headless widget, for local testing of the talk page.
 * It exposes the same JavaScript API and delivers "agent audio" over a real WebRTC connection,
 * so the audio tap, renderer, events and run tracking can be tested without a Dograh account. */
(function () {
  var cbs = {};
  var ctxAttr = document.currentScript && document.currentScript.getAttribute("data-dograh-context");
  window.__mockContext = ctxAttr ? JSON.parse(ctxAttr) : null;
  var audioCtx, pcs = [];

  function call(name, arg) { if (cbs[name]) cbs[name](arg); }

  function connectRemoteAudio() {
    audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    var osc = audioCtx.createOscillator();
    osc.frequency.value = 160;
    var gain = audioCtx.createGain();
    gain.gain.value = 0.4;
    var lfo = audioCtx.createOscillator();
    lfo.frequency.value = 4; // about 4 syllables a second
    var lfoGain = audioCtx.createGain();
    lfoGain.gain.value = 0.4;
    lfo.connect(lfoGain).connect(gain.gain);
    var dest = audioCtx.createMediaStreamDestination();
    osc.connect(gain).connect(dest);
    osc.start();
    lfo.start();
    var pc1 = new RTCPeerConnection();
    var pc2 = new RTCPeerConnection(); // the "widget's" connection: its remote track is the agent audio
    pcs = [pc1, pc2];
    pc1.onicecandidate = function (e) { if (e.candidate) pc2.addIceCandidate(e.candidate); };
    pc2.onicecandidate = function (e) { if (e.candidate) pc1.addIceCandidate(e.candidate); };
    pc2.ontrack = function (e) {
      var el = new Audio();
      el.srcObject = e.streams[0];
      el.play().catch(function () {});
    };
    dest.stream.getTracks().forEach(function (t) { pc1.addTrack(t, dest.stream); });
    return pc1.createOffer()
      .then(function (o) { return pc1.setLocalDescription(o); })
      .then(function () { return pc2.setRemoteDescription(pc1.localDescription); })
      .then(function () { return pc2.createAnswer(); })
      .then(function (a) { return pc2.setLocalDescription(a); })
      .then(function () { return pc1.setRemoteDescription(pc2.localDescription); });
  }

  window.DograhWidget = {
    start: function () {
      call("onCallStart");
      if (cbs.onStatusChange) cbs.onStatusChange("connecting", "Connecting", "");
      // Like the real widget: ask for the microphone, then connect after the server's set-up time
      // (window.__mockConnectDelayMs, default 0)
      var mic = navigator.mediaDevices && navigator.mediaDevices.getUserMedia
        ? navigator.mediaDevices.getUserMedia({ audio: true }).then(function (s) { window.__mockMic = s; }, function () {})
        : Promise.resolve();
      mic.then(function () {
        return new Promise(function (r) { setTimeout(r, window.__mockConnectDelayMs || 0); });
      }).then(connectRemoteAudio).then(function () {
        if (cbs.onStatusChange) cbs.onStatusChange("connected", "Connected", "");
        window.__mockStartedAt = Date.now();
        call("onCallConnected", { agentId: "agent-mock", workflowRunId: "wf-mock-1", token: "tok" });
      });
    },
    end: function () {
      pcs.forEach(function (pc) { pc.close(); });
      var secs = window.__mockStartedAt ? (Date.now() - window.__mockStartedAt) / 1000 : 0;
      call("onCallDisconnected", { agentId: "agent-mock", workflowRunId: "wf-mock-1", token: "tok", durationSeconds: secs });
      call("onCallEnd");
    },
    setContext: function (v) { window.__mockContext = Object.assign({}, window.__mockContext, v); },
    onCallStart: function (f) { cbs.onCallStart = f; },
    onCallConnected: function (f) { cbs.onCallConnected = f; },
    onCallDisconnected: function (f) { cbs.onCallDisconnected = f; },
    onCallEnd: function (f) { cbs.onCallEnd = f; },
    onStatusChange: function (f) { cbs.onStatusChange = f; },
    onError: function (f) { cbs.onError = f; },
  };
})();
