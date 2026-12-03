/*
 * OctaveBroadcast audio tap.
 * Load this BEFORE the Dograh widget script. It notices the agent's incoming WebRTC audio
 * (and any MediaStream given to an <audio>/<video> element) so the avatar renderer can read it.
 * It never changes or re-plays the audio; the widget keeps playing it as normal.
 */
(function () {
  "use strict";
  if (window.OBAudioTap) return;

  var listeners = [];
  var streams = [];

  function emit(stream) {
    if (!stream || streams.indexOf(stream) !== -1) return;
    try {
      if (!stream.getAudioTracks || stream.getAudioTracks().length === 0) return;
    } catch (e) {
      return;
    }
    streams.push(stream);
    listeners.forEach(function (fn) {
      try { fn(stream); } catch (e) { console.error("[OBAudioTap] listener failed", e); }
    });
  }

  window.OBAudioTap = {
    onRemoteAudio: function (fn) {
      listeners.push(fn);
      streams.forEach(function (s) { try { fn(s); } catch (e) { console.error(e); } });
    },
    streams: streams,
  };

  // 1) Remote tracks on any RTCPeerConnection created by the page (the Dograh widget's call)
  var Orig = window.RTCPeerConnection;
  if (typeof Orig === "function") {
    var Wrapped = function () {
      var pc = new (Function.prototype.bind.apply(Orig, [null].concat([].slice.call(arguments))))();
      pc.addEventListener("track", function (ev) {
        if (ev.track && ev.track.kind === "audio") {
          emit((ev.streams && ev.streams[0]) || new MediaStream([ev.track]));
        }
      });
      return pc;
    };
    Wrapped.prototype = Orig.prototype;
    try { Object.setPrototypeOf(Wrapped, Orig); } catch (e) { /* static methods still on Orig */ }
    window.RTCPeerConnection = Wrapped;
    if (window.webkitRTCPeerConnection) window.webkitRTCPeerConnection = Wrapped;
  }

  // 2) Backup: MediaStreams assigned to media elements
  var proto = window.HTMLMediaElement && window.HTMLMediaElement.prototype;
  var desc = proto && Object.getOwnPropertyDescriptor(proto, "srcObject");
  if (desc && desc.set && desc.get) {
    Object.defineProperty(proto, "srcObject", {
      configurable: true,
      enumerable: desc.enumerable,
      get: function () { return desc.get.call(this); },
      set: function (value) {
        desc.set.call(this, value);
        try {
          if (value && typeof MediaStream !== "undefined" && value instanceof MediaStream &&
              !(this.dataset && this.dataset.obIgnore)) {
            emit(value);
          }
        } catch (e) { /* ignore */ }
      },
    });
  }
})();
