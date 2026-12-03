"""A synthetic talking-face video and a matching fake landmark detector, for tests.

MediaPipe's model can't be downloaded in every environment, so tests draw a simple face whose
landmark positions are known exactly, then feed those positions through the real pipeline.
"""
from __future__ import annotations

import math
import subprocess
from pathlib import Path

import cv2
import numpy as np

from worker import landmarks as L
from worker.media import encode_frames

W, H, FPS = 640, 480, 25


def geometry(t: float) -> dict:
    calm = 40.0 <= t < 50.0  # a calm, closed-mouth stretch for the idle loop
    cx = 320 + (2 if calm else 14) * math.sin(0.5 * t)
    cy = 240 + (1 if calm else 6) * math.sin(0.7 * t)
    roll = math.radians((0.5 if calm else 3.0) * math.sin(0.3 * t))
    if calm:
        mouth_open = 1.5
        half_w = 30.0
    else:
        mouth_open = 1.5 + 22.0 * max(0.0, math.sin(6.0 * t) * (0.6 + 0.4 * math.sin(1.1 * t)))
        half_w = 30.0 * (1.0 + 0.18 * math.sin(1.7 * t))
    return {"cx": cx, "cy": cy, "roll": roll, "open": mouth_open, "half_w": half_w}


def _pt(g: dict, x: float, y: float) -> tuple[float, float]:
    c, s = math.cos(g["roll"]), math.sin(g["roll"])
    return g["cx"] + c * x - s * y, g["cy"] + s * x + c * y


def landmarks_at(t: float) -> np.ndarray:
    g = geometry(t)
    pts = np.tile(np.array(_pt(g, 0, 0), dtype=np.float32), (L.NUM_POINTS, 1))
    mo, hw = g["open"], g["half_w"]
    my = 55.0
    pts[L.EYE_L_OUT] = _pt(g, -62, -40)
    pts[L.EYE_R_OUT] = _pt(g, 62, -40)
    pts[L.NOSE_TIP] = _pt(g, 0, 12)
    pts[L.MOUTH_L] = _pt(g, -hw, my)
    pts[L.MOUTH_R] = _pt(g, hw, my)
    pts[L.LIP_UP_IN] = _pt(g, 0, my - mo / 2)
    pts[L.LIP_LO_IN] = _pt(g, 0, my + mo / 2)
    pts[L.LIP_UP_OUT] = _pt(g, 0, my - mo / 2 - 7)
    pts[L.LIP_LO_OUT] = _pt(g, 0, my + mo / 2 + 7)
    pts[L.CHIN] = _pt(g, 0, 118 + mo * 0.5)
    pts[L.FACE_L] = _pt(g, -95, 10)
    pts[L.FACE_R] = _pt(g, 95, 10)
    for k, idx in enumerate(L.LIPS_OUTER):
        if idx in (L.MOUTH_L, L.MOUTH_R, L.LIP_UP_OUT, L.LIP_LO_OUT):
            continue
        a = 2 * math.pi * k / len(L.LIPS_OUTER)
        pts[idx] = _pt(g, hw * math.cos(a), my + (mo / 2 + 7) * math.sin(a))
    return pts


def render_frame(t: float, rng: np.random.Generator) -> np.ndarray:
    g = geometry(t)
    img = np.full((H, W, 3), (90, 100, 110), dtype=np.uint8)
    center = tuple(int(v) for v in _pt(g, 0, 10))
    cv2.ellipse(img, center, (100, 135), math.degrees(g["roll"]), 0, 360, (150, 175, 215), -1)
    for ex in (-48, 48):
        cv2.circle(img, tuple(int(v) for v in _pt(g, ex, -40)), 10, (40, 30, 30), -1)
    cv2.circle(img, tuple(int(v) for v in _pt(g, 0, 12)), 7, (120, 140, 190), -1)
    mc = tuple(int(v) for v in _pt(g, 0, 55))
    axes = (int(g["half_w"]), int(g["open"] / 2 + 7))
    cv2.ellipse(img, mc, axes, math.degrees(g["roll"]), 0, 360, (70, 60, 170), -1)
    cv2.ellipse(img, mc, (max(int(g["half_w"]) - 6, 2), max(int(g["open"] / 2), 1)), math.degrees(g["roll"]), 0, 360,
                (30, 20, 40), -1)
    noise = rng.integers(-6, 7, size=img.shape, dtype=np.int16)
    return np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8)


def make_video(path: Path, seconds: float = 60.0) -> Path:
    rng = np.random.default_rng(7)
    silent = path.with_suffix(".noaudio.mp4")
    frames = (render_frame(i / FPS, rng) for i in range(int(seconds * FPS)))
    encode_frames(frames, W, H, FPS, silent, crf=20)
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(silent), "-f", "lavfi", "-i",
         f"sine=frequency=220:duration={seconds}", "-shortest", "-c:v", "copy", "-c:a", "aac", str(path)],
        check=True,
    )
    silent.unlink(missing_ok=True)
    return path


class SyntheticDetector:
    def detect(self, frame_bgr: np.ndarray, timestamp_ms: int):
        return landmarks_at(timestamp_ms / 1000.0), 1

    def close(self) -> None:
        pass
