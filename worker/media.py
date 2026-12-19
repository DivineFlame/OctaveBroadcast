"""FFmpeg helpers."""
from __future__ import annotations

import json
import subprocess
import wave
from collections.abc import Iterable
from pathlib import Path

import numpy as np


class MediaError(RuntimeError):
    pass


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()[-5:]
        raise MediaError(f"{cmd[0]} failed: {' | '.join(tail)}")
    return proc


def probe(path: Path) -> dict:
    proc = _run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)])
    info = json.loads(proc.stdout or "{}")
    video = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    if video is None:
        raise MediaError("The file has no video track")
    duration = float(info.get("format", {}).get("duration") or video.get("duration") or 0.0)
    return {
        "duration": duration,
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "has_audio": audio is not None,
    }


def normalize_video(src: Path, dst: Path, fps: int, max_height: int) -> None:
    """Constant frame rate, the SHORT side at most max_height (even size), no audio. Rotation metadata is applied.

    Limiting the short side keeps portrait (phone) videos at full face size: 720x1280 stays 720x1280 instead of
    shrinking to 406x720, which made the face, and so the mouth images, small and soft.
    """
    m = int(max_height)
    vf = (f"fps={fps},scale=w='if(gt(iw,ih),-2,2*trunc(min({m},iw)/2))'"
          f":h='if(gt(iw,ih),2*trunc(min({m},ih)/2),-2)':flags=lanczos")
    _run([
        "ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", vf, "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", str(dst),
    ])


def extract_audio(src: Path, dst: Path, sample_rate: int = 16000, start: float | None = None,
                  duration: float | None = None) -> None:
    cmd = ["ffmpeg", "-y", "-v", "error"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le", str(dst)]
    _run(cmd)


def read_wav_mono(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as wf:
        sr = wf.getframerate()
        data = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        if wf.getnchannels() > 1:
            data = data.reshape(-1, wf.getnchannels()).mean(axis=1)
    return data, sr


def encode_frames(frames: Iterable[np.ndarray], width: int, height: int, fps: int, dst: Path, crf: int = 23) -> None:
    """Encode BGR frames to an H.264 MP4 that plays inline on phones."""
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{width}x{height}",
        "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-profile:v", "main", str(dst),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    try:
        for frame in frames:
            proc.stdin.write(np.ascontiguousarray(frame).tobytes())
    except BrokenPipeError:
        pass
    finally:
        proc.stdin.close()
    stderr = proc.stderr.read().decode(errors="ignore") if proc.stderr else ""
    if proc.wait() != 0:
        raise MediaError(f"ffmpeg encode failed: {stderr.strip()[-300:]}")
