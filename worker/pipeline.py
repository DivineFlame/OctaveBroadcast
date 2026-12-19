"""Turn an uploaded face video into an avatar pack for the browser renderer.

Avatar pack (served publicly at /media/avatars/<id>/pack/):
  manifest.json   geometry, mouth library index, loop transforms, statistics
  idle.mp4        calm idle loop (ping-pong, seamless)
  listen.mp4      listening loop (ping-pong, seamless)
  mouth_N.webp    sheets of mouth images (RGBA, soft edges) in a canonical face space
  poster.jpg      first idle frame
  still.jpg       one straight, front-facing frame (mouth closed, eyes open): the avatar's steady posture
A clean voice sample for cloning is written to the private folder.
"""
from __future__ import annotations

import json
import logging
import math
import shutil
import tempfile
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from . import landmarks as L
from .media import MediaError, encode_frames, extract_audio, normalize_video, probe, read_wav_mono

log = logging.getLogger("worker.pipeline")

Report = Callable[[int, str], None]

CANON_EYE = 160.0  # canonical distance between the outer eye corners, in canonical units (= patch pixels)
SHEET_MAX = 2048
MIN_PATCHES = 20


class PipelineError(RuntimeError):
    """An error with a message that is safe and useful to show to the user."""


@dataclass
class Options:
    fps: int = 25
    max_height: int = 720
    max_patches: int = 240
    loop_seconds: float = 6.0
    idle_range: tuple[float, float] | None = None
    listen_range: tuple[float, float] | None = None
    model_path: str = "/models/face_landmarker.task"


@dataclass
class Analysis:
    fps: int
    width: int
    height: int
    pts: np.ndarray      # (n, 478, 2) float32, NaN where no face
    faces: np.ndarray    # (n,) number of faces found
    valid: np.ndarray    # (n,) bool: one usable face
    open: np.ndarray     # inner-lip gap / eye distance
    width_m: np.ndarray  # mouth-corner distance / eye distance
    yaw: np.ndarray
    roll: np.ndarray     # degrees
    sharp: np.ndarray    # Laplacian variance of the mouth area
    motion: np.ndarray   # head movement per frame / eye distance
    change: np.ndarray   # how much the whole picture changed from the previous frame (0..1), for finding cuts
    skin: np.ndarray     # (n, 3) mean Lab colour of the cheeks, NaN where no face

    @property
    def n(self) -> int:
        return len(self.valid)


# ---------------------------------------------------------------- geometry helpers


def similarity_transform(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """Least-squares similarity (rotation, uniform scale, translation) mapping src -> dst. Returns 2x3."""
    src = np.asarray(src, dtype=np.float64)
    dst = np.asarray(dst, dtype=np.float64)
    mu_s, mu_d = src.mean(axis=0), dst.mean(axis=0)
    s0, d0 = src - mu_s, dst - mu_d
    cov = d0.T @ s0 / len(src)
    u, s, vt = np.linalg.svd(cov)
    d = np.eye(2)
    if np.linalg.det(u) * np.linalg.det(vt) < 0:
        d[1, 1] = -1.0
    r = u @ d @ vt
    var_s = (s0 ** 2).sum() / len(src)
    scale = float(np.trace(np.diag(s) @ d) / var_s) if var_s > 0 else 1.0
    t = mu_d - scale * r @ mu_s
    m = np.zeros((2, 3))
    m[:, :2] = scale * r
    m[:, 2] = t
    return m


def apply_affine(m: np.ndarray, pts: np.ndarray) -> np.ndarray:
    return np.asarray(pts, dtype=np.float64) @ m[:, :2].T + m[:, 2]


def _dist(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.hypot(*(a - b)))


# ---------------------------------------------------------------- pass 1: analyse every frame


def analyse_video(path: Path, detector: L.Detector, fps: int, report: Report) -> Analysis:
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise PipelineError("The video could not be opened after conversion.")
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 1
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    pts_list, faces, opens, widths, yaws, rolls, sharps = [], [], [], [], [], [], []
    changes, skins = [], []
    prev_thumb = None
    nan_pts = np.full((L.NUM_POINTS, 2), np.nan, dtype=np.float32)
    i = 0
    last_report = 0.0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            thumb = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (64, 64),
                               interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
            changes.append(float(np.mean(np.abs(thumb - prev_thumb))) if prev_thumb is not None else 0.0)
            prev_thumb = thumb
            pts, n_faces = detector.detect(frame, int(round(i * 1000.0 / fps)))
            usable = pts is not None and pts.shape[0] >= L.NUM_POINTS
            eye = _dist(pts[L.EYE_L_OUT], pts[L.EYE_R_OUT]) if usable else 0.0
            if usable and eye < 24.0:  # face far too small to use
                usable = False
            if usable:
                pts_list.append(pts[: L.NUM_POINTS].astype(np.float32))
                opens.append(_dist(pts[L.LIP_UP_IN], pts[L.LIP_LO_IN]) / eye)
                widths.append(_dist(pts[L.MOUTH_L], pts[L.MOUTH_R]) / eye)
                dl, dr = _dist(pts[L.NOSE_TIP], pts[L.FACE_L]), _dist(pts[L.NOSE_TIP], pts[L.FACE_R])
                yaws.append((dl - dr) / max(dl + dr, 1e-6))
                dx, dy = pts[L.EYE_R_OUT] - pts[L.EYE_L_OUT]
                rolls.append(math.degrees(math.atan2(dy, dx)))
                lips = pts[L.LIPS_OUTER]
                x0, y0 = lips.min(axis=0)
                x1, y1 = lips.max(axis=0)
                pad_x, pad_y = (x1 - x0) * 0.2, (y1 - y0) * 0.4
                xa, ya = max(int(x0 - pad_x), 0), max(int(y0 - pad_y), 0)
                xb, yb = min(int(x1 + pad_x), width), min(int(y1 + pad_y), height)
                crop = frame[ya:yb, xa:xb]
                if crop.size:
                    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
                    sharps.append(float(cv2.Laplacian(gray, cv2.CV_64F).var()))
                else:
                    sharps.append(0.0)
                # Cheek colour: small boxes halfway between the nose and each side of the face
                box = max(int(eye * 0.12), 2)
                cols = []
                for side in (L.FACE_L, L.FACE_R):
                    cx, cy = (pts[L.NOSE_TIP] + pts[side]) / 2
                    patch = frame[max(int(cy) - box, 0):int(cy) + box, max(int(cx) - box, 0):int(cx) + box]
                    if patch.size:
                        cols.append(cv2.cvtColor(patch, cv2.COLOR_BGR2LAB).reshape(-1, 3).mean(axis=0))
                skins.append(np.mean(cols, axis=0) if cols else np.full(3, np.nan))
            else:
                pts_list.append(nan_pts)
                opens.append(np.nan)
                widths.append(np.nan)
                yaws.append(np.nan)
                rolls.append(np.nan)
                sharps.append(np.nan)
                skins.append(np.full(3, np.nan))
            faces.append(n_faces)
            i += 1
            now = time.monotonic()
            if now - last_report > 2.0:
                last_report = now
                report(10 + int(45 * min(i / total, 1.0)), f"Tracking your face: frame {i} of about {total}")
    finally:
        cap.release()
    if i == 0:
        raise PipelineError("No frames could be read from the video.")

    pts_arr = np.stack(pts_list)
    faces_arr = np.array(faces, dtype=np.int32)
    valid = ~np.isnan(np.array(opens)) & (faces_arr == 1)
    nose = pts_arr[:, L.NOSE_TIP, :]
    eye = np.hypot(*(pts_arr[:, L.EYE_R_OUT, :] - pts_arr[:, L.EYE_L_OUT, :]).T)
    motion = np.full(i, np.nan)
    step = np.hypot(*(np.diff(nose, axis=0)).T) / np.maximum(eye[1:], 1e-6)
    motion[1:] = step
    motion[0] = 0.0
    return Analysis(
        fps=fps, width=width, height=height, pts=pts_arr, faces=faces_arr, valid=valid,
        open=np.array(opens, dtype=np.float64), width_m=np.array(widths, dtype=np.float64),
        yaw=np.array(yaws, dtype=np.float64), roll=np.array(rolls, dtype=np.float64),
        sharp=np.array(sharps, dtype=np.float64), motion=motion,
        change=np.array(changes, dtype=np.float64), skin=np.array(skins, dtype=np.float64),
    )


# ---------------------------------------------------------------- shots (videos joined from several clips)


def find_shots(an: Analysis) -> list[tuple[int, int]]:
    """Split the video where the picture jumps: a cut between clips, or the face suddenly at another size or place.

    A single-take recording is one shot. Videos joined from several clips (AI-generated ones often are) have a
    cut every few seconds, and each clip frames and even renders the face a little differently.
    """
    n = an.n
    if n < 2:
        return [(0, n)]
    change = np.nan_to_num(an.change, nan=0.0)
    thresh = max(0.06, 8.0 * float(np.median(change[1:])))
    eye = np.hypot(*(an.pts[:, L.EYE_R_OUT] - an.pts[:, L.EYE_L_OUT]).T)
    mid = (an.pts[:, L.EYE_L_OUT] + an.pts[:, L.EYE_R_OUT]) / 2
    cuts = [0]
    for i in range(1, n):
        jump = False
        if an.valid[i] and an.valid[i - 1] and eye[i - 1] > 0:
            size = abs(eye[i] / eye[i - 1] - 1.0)
            move = float(np.hypot(*(mid[i] - mid[i - 1]))) / eye[i - 1]
            jump = size > 0.12 or move > 0.35
        if (change[i] > thresh or jump) and i - cuts[-1] >= an.fps // 2:
            cuts.append(i)
    cuts.append(n)
    return [(cuts[k], cuts[k + 1]) for k in range(len(cuts) - 1)]


@dataclass
class ShotChoice:
    use: np.ndarray            # (n,) bool: frames the avatar is built from
    main: tuple[int, int]
    shots: int                 # how many shots the video has
    used: int                  # how many of them are used


def choose_shots(an: Analysis, shots: list[tuple[int, int]]) -> ShotChoice:
    """The best shot (closest, straight-on, sharp, with closed and open mouths), plus any that match it.

    Matching means the same face size, the same cheek colour (lighting) and the same face shape, so mouth images
    from those shots fit the main shot's face. Everything else is left out.
    """
    n = an.n
    if len(shots) <= 1:
        return ShotChoice(use=np.ones(n, dtype=bool), main=(0, n), shots=1, used=1)
    eye = np.hypot(*(an.pts[:, L.EYE_R_OUT] - an.pts[:, L.EYE_L_OUT]).T)
    mid_y = (an.pts[:, L.EYE_L_OUT, 1] + an.pts[:, L.EYE_R_OUT, 1]) / 2
    lip_y = (an.pts[:, L.LIP_UP_OUT, 1] + an.pts[:, L.LIP_LO_OUT, 1]) / 2
    shape = (lip_y - mid_y) / np.maximum(eye, 1e-6)     # eyes-to-mouth distance in eye widths
    ok_open = an.valid & ~np.isnan(an.open)
    spread_all = float(np.nanpercentile(an.open[ok_open], 90) - np.nanpercentile(an.open[ok_open], 10)) if ok_open.any() else 1.0
    closed_all = float(np.nanpercentile(an.open[ok_open], 20)) if ok_open.any() else 0.0
    stats = []
    for s, e in shots:
        v = np.flatnonzero(ok_open[s:e]) + s
        if len(v) < an.fps * 1.5:
            stats.append(None)
            continue
        o = an.open[v]
        stats.append({
            "eye": float(np.median(eye[v])),
            "frontal": float(np.mean((np.abs(an.yaw[v]) < 0.08) & (np.abs(an.roll[v]) < 6.0))),
            "spread": float(np.percentile(o, 90) - np.percentile(o, 10)),
            "closed": float(np.percentile(o, 10)),
            "sharp": float(np.median(an.sharp[v])),
            "len": len(v),
            "skin": np.nanmedian(an.skin[v], axis=0),
            "shape": float(np.median(shape[v])),
        })
    good = [k for k, st in enumerate(stats) if st is not None]
    if not good:
        return ShotChoice(use=np.ones(n, dtype=bool), main=(0, n), shots=len(shots), used=len(shots))
    max_eye = max(stats[k]["eye"] for k in good)
    max_sharp = max(stats[k]["sharp"] for k in good) or 1.0

    def score(st: dict) -> float:
        return (1.5 * st["eye"] / max_eye + st["frontal"]
                + min(1.0, st["spread"] / max(spread_all, 1e-6))
                + 0.5 * st["sharp"] / max_sharp
                + 0.5 * min(1.0, st["len"] / (4.0 * an.fps))
                - (1.0 if st["closed"] > closed_all else 0.0))  # needs a closed mouth for the still picture

    main_k = max(good, key=lambda k: score(stats[k]))
    m = stats[main_k]
    use = np.zeros(n, dtype=bool)
    used = 0
    for k in good:
        st = stats[k]
        match = k == main_k or (
            abs(st["eye"] / m["eye"] - 1.0) < 0.10
            and float(np.linalg.norm(st["skin"] - m["skin"])) < 6.0
            and abs(st["shape"] - m["shape"]) < 0.03
        )
        if match:
            s, e = shots[k]
            use[s:e] = True
            used += 1
    return ShotChoice(use=use, main=shots[main_k], shots=len(shots), used=used)


def longest_run(mask: np.ndarray) -> int:
    best = run = 0
    for v in mask:
        run = run + 1 if v else 0
        best = max(best, run)
    return best


# ---------------------------------------------------------------- canonical face space


def canonical_anchors(an: Analysis) -> np.ndarray:
    idx = np.flatnonzero(an.valid)
    if len(idx) > 3000:
        idx = idx[:: len(idx) // 3000 + 1]
    rel = []
    for i in idx:
        p = an.pts[i]
        m = similarity_transform(p[[L.EYE_L_OUT, L.EYE_R_OUT]], np.array([[0.0, 0.0], [1.0, 0.0]]))
        rel.append(apply_affine(m, p[[L.NOSE_TIP]])[0])
    nx, ny = np.median(np.array(rel), axis=0)
    ox, oy = 0.0, 0.0
    return np.array([
        [ox - CANON_EYE / 2, oy],
        [ox + CANON_EYE / 2, oy],
        [ox + (nx - 0.5) * CANON_EYE, oy + ny * CANON_EYE],
    ])


def frame_transform(pts: np.ndarray, anchors: np.ndarray) -> np.ndarray:
    """Frame pixels -> canonical units."""
    return similarity_transform(pts[[L.EYE_L_OUT, L.EYE_R_OUT, L.NOSE_TIP]], anchors)


@dataclass
class PatchGeometry:
    x0: int
    y0: int
    w: int
    h: int
    mouth_cx: float  # in patch pixels
    mouth_cy: float


def patch_geometry(an: Analysis, anchors: np.ndarray) -> PatchGeometry:
    idx = np.flatnonzero(an.valid)
    if len(idx) > 1500:
        idx = idx[:: len(idx) // 1500 + 1]
    lips_all, chin_all, nose_all = [], [], []
    for i in idx:
        m = frame_transform(an.pts[i], anchors)
        lips_all.append(apply_affine(m, an.pts[i][L.LIPS_OUTER]))
        chin_all.append(apply_affine(m, an.pts[i][[L.CHIN]])[0])
        nose_all.append(apply_affine(m, an.pts[i][[L.NOSE_TIP]])[0])
    lips = np.mean(np.array(lips_all), axis=0)
    chin = np.percentile(np.array(chin_all), 90, axis=0)  # lower chin position (mouth open)
    nose = np.mean(np.array(nose_all), axis=0)
    lx0, ly0 = lips.min(axis=0)
    lx1, ly1 = lips.max(axis=0)
    lw = lx1 - lx0
    x0 = lx0 - 0.42 * lw
    x1 = lx1 + 0.42 * lw
    y0 = nose[1] + 0.12 * (ly0 - nose[1])
    # Room below the chin (mouth wide open), so the chin stays inside the opaque part of the mask
    y1 = chin[1] + 0.32 * max(chin[1] - ly0, 1.0)
    xi, yi = int(math.floor(x0)), int(math.floor(y0))
    w = int(math.ceil(x1 - xi))
    h = int(math.ceil(y1 - yi))
    w += w % 2
    h += h % 2
    return PatchGeometry(x0=xi, y0=yi, w=w, h=h, mouth_cx=(lx0 + lx1) / 2 - xi, mouth_cy=(ly0 + ly1) / 2 - yi)


def _smoothstep(t: np.ndarray) -> np.ndarray:
    t = np.clip(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def soft_mask(geo: PatchGeometry) -> np.ndarray:
    """Soft mask over the whole lower face: lips, cheeks beside them, chin and jaw.

    It is fully opaque from the upper lip down past the chin, so the jaw and chin come from the same mouth image
    as the lips and move with the voice. (A mask that faded out across the chin let the jaw of the video
    underneath show through, and that jaw moves with the original recording's words, not the agent's.)
    It fades in below the nose, at the sides, and on the neck below the chin, and reaches zero before every edge.
    """
    cx, cy = float(geo.mouth_cx), float(geo.mouth_cy)
    ax = max(min(cx, geo.w - cx) - 2.0, 2.0)
    yy, xx = np.mgrid[0:geo.h, 0:geo.w].astype(np.float32)
    top = _smoothstep(yy / max(0.6 * cy, 2.0))                          # below the nose to the upper lip
    bottom = _smoothstep((geo.h - 2.0 - yy) / max(0.16 * geo.h, 2.0))  # on the neck, below the chin
    nx = np.abs(xx - cx) / ax
    below = np.clip((yy - cy) / max(geo.h - cy, 1.0), 0.0, 1.0)
    limit = 1.0 - 0.25 * below                                          # the face narrows towards the chin
    sides = _smoothstep((limit - nx) / 0.4)
    return (top * bottom * sides).astype(np.float32)


def warp_patch(frame: np.ndarray, m_canon: np.ndarray, geo: PatchGeometry) -> np.ndarray:
    shift = np.array([[1.0, 0.0, -geo.x0], [0.0, 1.0, -geo.y0]])
    full = np.vstack([m_canon, [0.0, 0.0, 1.0]])
    t = shift @ full
    return cv2.warpAffine(frame, t, (geo.w, geo.h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)


# ---------------------------------------------------------------- loop windows


def _window_from_range(an: Analysis, rng: tuple[float, float], label: str) -> tuple[int, int]:
    s = max(int(round(rng[0] * an.fps)), 0)
    e = min(int(round(rng[1] * an.fps)), an.n)
    if e - s < an.fps * 2:
        raise PipelineError(f"The {label} loop time range is outside the video or shorter than 2 seconds.")
    if an.valid[s:e].mean() < 0.8:
        raise PipelineError(f"Your face isn't clearly visible in the {label} loop time range you chose.")
    return s, e


def best_window(an: Analysis, length: int, motion_weight: float,
                exclude: tuple[int, int] | None = None) -> tuple[int, int] | None:
    n = an.n
    length = min(length, n)
    talk_open = np.nanmedian(an.open[an.valid]) if an.valid.any() else 1.0
    open_n = np.where(an.valid, an.open / max(talk_open, 1e-6), np.nan)
    motion = np.where(an.valid, an.motion * 40.0, np.nan)
    best, best_score = None, math.inf
    step = max(1, an.fps // 5)
    for s in range(0, n - length + 1, step):
        e = s + length
        if exclude and not (e <= exclude[0] - an.fps or s >= exclude[1] + an.fps):
            continue
        seg_open = open_n[s:e]
        if np.isnan(seg_open).mean() > 0.1:
            continue
        score = float(np.nanmean(seg_open) + 2.0 * np.nanstd(seg_open) + motion_weight * np.nanmean(motion[s:e]))
        if score < best_score:
            best, best_score = (s, e), score
    return best


def talk_window(an: Analysis, length: int) -> tuple[int, int] | None:
    """The loop played while the avatar speaks: natural head movement, mouth mostly closed underneath.

    Head movement is aimed at the livelier end of the video (the 70th percentile of window averages), not the
    most extreme, so nods and tilts look like conversation rather than restlessness. The mouth images now cover
    the jaw and chin too, but a mostly closed mouth underneath still keeps the cheeks at the edge of the mask calm.
    """
    n = an.n
    length = min(length, n)
    if length < an.fps * 2:
        return None
    talk_open = np.nanmedian(an.open[an.valid]) if an.valid.any() else 1.0
    open_n = np.where(an.valid, an.open / max(talk_open, 1e-6), np.nan)
    motion = np.where(an.valid, an.motion * 40.0, np.nan)
    yaw = np.where(an.valid, np.abs(an.yaw), np.nan)
    step = max(1, an.fps // 5)
    windows = []
    for s in range(0, n - length + 1, step):
        e = s + length
        if np.isnan(open_n[s:e]).mean() > 0.1:
            continue
        m = float(np.nanmean(motion[s:e]))
        jerk = float(np.nanpercentile(motion[s:e], 95))
        windows.append((s, e, m, jerk, float(np.nanmean(open_n[s:e])), float(np.nanstd(open_n[s:e])),
                        float(np.nanmean(yaw[s:e]))))
    if not windows:
        return None
    target = float(np.percentile([w[2] for w in windows], 70))
    jerk_cap = float(np.percentile([w[3] for w in windows], 90))
    best, best_score = None, math.inf
    for s, e, m, jerk, o_mean, o_std, y in windows:
        score = (o_mean + 2.0 * o_std
                 + 3.0 * abs(m - target) / max(target, 1e-3)
                 + (2.0 if jerk > jerk_cap else 0.0)
                 + 0.05 * max(y - 12.0, 0.0))     # turned well away from the camera
        if score < best_score:
            best, best_score = (s, e), score
    return best


def loop_transforms(an: Analysis, s: int, e: int, anchors: np.ndarray) -> list[np.ndarray]:
    mats: list[np.ndarray | None] = []
    for i in range(s, e):
        mats.append(frame_transform(an.pts[i], anchors) if an.valid[i] else None)
    known = [k for k, m in enumerate(mats) if m is not None]
    if not known:
        raise PipelineError("Your face wasn't found in the chosen loop.")
    filled = []
    for k, m in enumerate(mats):
        if m is None:
            nearest = min(known, key=lambda j: abs(j - k))
            m = mats[nearest]
        filled.append(m)
    arr = np.stack(filled)
    smooth = np.empty_like(arr)
    for k in range(len(arr)):
        a, b = max(0, k - 2), min(len(arr), k + 3)
        smooth[k] = arr[a:b].mean(axis=0)
    return list(smooth)


def ping_pong(indices: list) -> list:
    if len(indices) < 3:
        return list(indices)
    return list(indices) + list(indices[-2:0:-1])


# ---------------------------------------------------------------- mouth library


def select_mouth_frames(an: Analysis, max_patches: int) -> list[int]:
    cand = an.valid & (np.abs(an.yaw) < 0.15) & (np.abs(an.roll) < 15.0) & ~np.isnan(an.sharp)
    idx = np.flatnonzero(cand)
    if len(idx) < MIN_PATCHES:
        raise PipelineError(
            "Not enough clear, front-facing frames of your mouth. Record facing the camera with your head mostly still."
        )
    # Note: sharpness is compared only within a mouth-shape bin. Open mouths have large dark areas that
    # score lower than closed ones, so a global sharpness cut would remove the open shapes.
    o, w = an.open[idx], an.width_m[idx]
    o_edges = np.percentile(o, np.linspace(0, 100, 11))[1:-1]
    w_edges = np.percentile(w, np.linspace(0, 100, 6))[1:-1]
    ob = np.searchsorted(o_edges, o, side="right")
    wb = np.searchsorted(w_edges, w, side="right")
    bins: dict[tuple[int, int], list[int]] = {}
    for k, frame_i in enumerate(idx):
        bins.setdefault((int(ob[k]), int(wb[k])), []).append(int(frame_i))
    quota = max(1, math.ceil(max_patches / max(len(bins), 1)))
    picked: list[int] = []
    for members in bins.values():
        members.sort(key=lambda f: -an.sharp[f])
        if len(members) >= 5:  # drop the blurriest fifth of each bin
            members = members[: max(1, int(len(members) * 0.8))]
        chosen: list[int] = []
        for f in members:
            if all(abs(f - c) >= 4 for c in chosen):
                chosen.append(f)
            if len(chosen) >= quota:
                break
        picked.extend(chosen)
    if len(picked) > max_patches:
        # Trim evenly across bins rather than by raw sharpness (which favours closed mouths)
        rng = np.random.default_rng(0)
        picked = list(rng.choice(np.array(picked), size=max_patches, replace=False))
    if len(picked) < MIN_PATCHES:
        raise PipelineError("Not enough varied mouth shapes were found. Talk naturally for at least 2 minutes.")
    return sorted(int(f) for f in picked)


EYE_L_UP, EYE_L_LO, EYE_R_UP, EYE_R_LO = 159, 145, 386, 374
# Each eye on the still picture: outer corner, inner corner, upper lid, lower lid, middle of the eyebrow
EYE_POINTS = ((33, 133, 159, 145, 105), (263, 362, 386, 374, 334))


def still_face(pts: np.ndarray) -> dict:
    """Where the chin and eyes are on the still picture (frame pixels): for head movement, blinks and glances."""
    def xy(i: int) -> list[float]:
        return [round(float(pts[i][0]), 1), round(float(pts[i][1]), 1)]

    return {
        "chin": xy(L.CHIN),
        "eyes": [{"outer": xy(o), "inner": xy(i), "upper": xy(u), "lower": xy(lo), "brow": xy(b)}
                 for o, i, u, lo, b in EYE_POINTS],
    }


def still_frame(an: Analysis) -> int:
    """The steadiest straight-on frame: facing the camera, head level, mouth closed, eyes open, sharp.

    The avatar shows this one picture the whole time (with nods and the mouth images on top), so the head
    never turns or winks the way the recording did.
    """
    idx = np.flatnonzero(an.valid & ~np.isnan(an.open) & ~np.isnan(an.sharp))
    if len(idx) == 0:
        raise PipelineError("Your face wasn't found clearly in the video.")
    p = an.pts[idx]
    eye = np.hypot(*(p[:, L.EYE_R_OUT] - p[:, L.EYE_L_OUT]).T)
    eyes_open = (np.hypot(*(p[:, EYE_L_UP] - p[:, EYE_L_LO]).T) + np.hypot(*(p[:, EYE_R_UP] - p[:, EYE_R_LO]).T)) / (2 * eye)
    mid_y = (p[:, L.EYE_L_OUT, 1] + p[:, L.EYE_R_OUT, 1]) / 2
    nose_drop = (p[:, L.NOSE_TIP, 1] - mid_y) / eye           # head tilted up or down changes this
    open_ = an.open[idx]
    motion = np.nan_to_num(an.motion[idx], nan=1.0)
    sharp = an.sharp[idx]
    cost = (
        (np.abs(an.yaw[idx]) / 0.04) ** 2                       # facing the camera
        + (np.abs(an.roll[idx]) / 3.0) ** 2                     # head level
        + (np.abs(nose_drop - np.median(nose_drop)) / 0.04) ** 2  # not looking up or down
        + 4.0 * np.clip(open_ / max(np.percentile(open_, 15), 1e-3) - 1.0, 0, None) ** 2  # mouth closed
        + 6.0 * np.clip(1.0 - eyes_open / max(np.median(eyes_open), 1e-3), 0, None) / 0.15  # eyes open, no blink
        + (motion / max(np.median(motion), 1e-4)) * 0.5        # not mid-movement (no motion blur)
        - 0.5 * sharp / max(np.median(sharp), 1e-3)             # crisp
    )
    return int(idx[int(np.argmin(cost))])


def jaw_points(pts: np.ndarray, m: np.ndarray, geo: PatchGeometry) -> tuple[float, float, float]:
    """Upper lip, lower lip and chin heights inside the mouth image (patch pixels)."""
    ys = apply_affine(m, pts[[L.LIP_UP_OUT, L.LIP_LO_OUT, L.CHIN]])[:, 1] - geo.y0
    return float(ys[0]), float(ys[1]), float(ys[2])


def _masked_stats(lab: np.ndarray, mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    wsum = mask.sum()
    mu = (lab * mask[..., None]).reshape(-1, 3).sum(axis=0) / wsum
    var = (((lab - mu) ** 2) * mask[..., None]).reshape(-1, 3).sum(axis=0) / wsum
    return mu, np.sqrt(np.maximum(var, 1e-6))


def skin_ring(mask: np.ndarray) -> np.ndarray:
    """Weights for the skin around the mouth: the mask's soft edge, not the lips or the open mouth.

    Colour is matched on this ring only. Matching on the whole patch would brighten open-mouth images (a dark
    mouth lowers the average) and grey out the teeth and the inside of the mouth.
    """
    return np.clip(4.0 * mask * (1.0 - mask), 0.0, 1.0).astype(np.float32)


def color_match(patch: np.ndarray, mask: np.ndarray, ref_mu: np.ndarray, ref_sd: np.ndarray | None = None) -> np.ndarray:
    """Shift the patch's colour so the skin around the mouth matches the idle loop (lighting and white balance)."""
    lab = cv2.cvtColor(patch, cv2.COLOR_BGR2LAB).astype(np.float32)
    mu, _ = _masked_stats(lab, skin_ring(mask))
    shift = np.clip(ref_mu - mu, -25.0, 25.0)
    out = lab + shift
    return cv2.cvtColor(np.clip(out, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)


def blend_into(patch: np.ndarray, base: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Seamless (Poisson) blend of a mouth image into the still picture's own lower face.

    Inside, the mouth image keeps its detail (lips, teeth, jaw shape, shading); at the edges it takes the still
    picture's exact brightness and colour. Mouth images come from other frames with other lighting, so without
    this a darker shadow under the chin or a lighter cheek shows as a band where the image fades out.
    """
    m = (mask > 0.02).astype(np.uint8) * 255
    m = cv2.erode(m, np.ones((3, 3), np.uint8))
    x, y, w, h = cv2.boundingRect(m)
    if w < 4 or h < 4 or x < 1 or y < 1 or x + w >= patch.shape[1] or y + h >= patch.shape[0]:
        return patch
    try:
        return cv2.seamlessClone(patch, base, m, (x + w // 2, y + h // 2), cv2.NORMAL_CLONE)
    except cv2.error:
        return patch


def soften(patch: np.ndarray, sigma: float = 0.4) -> np.ndarray:
    """A touch of blur so the mouth isn't crisper than the compressed video it is placed on."""
    return cv2.GaussianBlur(patch, (0, 0), sigma)


def build_sheets(patches: list[np.ndarray], mask: np.ndarray, geo: PatchGeometry, out_dir: Path,
                 quality: int = 82) -> tuple[list[str], list[tuple[int, int, int]]]:
    cols = max(1, SHEET_MAX // geo.w)
    rows = max(1, SHEET_MAX // geo.h)
    per_sheet = cols * rows
    alpha = (np.clip(mask, 0, 1) * 255).astype(np.uint8)
    names: list[str] = []
    places: list[tuple[int, int, int]] = []
    for sheet_i in range(math.ceil(len(patches) / per_sheet)):
        chunk = patches[sheet_i * per_sheet:(sheet_i + 1) * per_sheet]
        used_rows = math.ceil(len(chunk) / cols)
        sheet = np.zeros((used_rows * geo.h, min(cols, len(chunk)) * geo.w, 4), dtype=np.uint8)
        for k, patch in enumerate(chunk):
            r, c = divmod(k, cols)
            y, x = r * geo.h, c * geo.w
            rgba = np.dstack([cv2.cvtColor(patch, cv2.COLOR_BGR2RGB), alpha])
            sheet[y:y + geo.h, x:x + geo.w] = rgba
            places.append((sheet_i, x, y))
        name = f"mouth_{sheet_i}.webp"
        Image.fromarray(sheet, "RGBA").save(out_dir / name, "WEBP", quality=quality, method=4)
        names.append(name)
    return names, places


# ---------------------------------------------------------------- voice sample


def pick_voice_window(wav: np.ndarray, sr: int, seconds: float = 15.0) -> float | None:
    if len(wav) < sr * 5:
        return None
    hop = sr // 2
    frames = len(wav) // hop
    rms = np.array([np.sqrt(np.mean(wav[k * hop:(k + 1) * hop] ** 2) + 1e-12) for k in range(frames)])
    win = int(seconds * 2)
    if frames <= win:
        return 0.0
    # Prefer steady speech: high median loudness, few silent gaps
    best, best_score = 0, -1.0
    floor = np.percentile(rms, 20)
    for s in range(0, frames - win):
        seg = rms[s:s + win]
        score = float(np.median(seg)) * float((seg > floor * 2).mean())
        if score > best_score:
            best, best_score = s, score
    return best * 0.5


# ---------------------------------------------------------------- the full build


@dataclass
class BuildResult:
    duration: float
    patch_count: int
    pack_bytes: int
    idle_window: tuple[float, float]
    listen_window: tuple[float, float]
    talk_window: tuple[float, float]
    valid_ratio: float
    voice_sample: bool
    still_time: float = 0.0
    shots: int = 1                   # clips found in the video
    shots_used: int = 1              # clips the avatar was built from
    main_shot: tuple[float, float] = (0.0, 0.0)


def build_avatar_pack(src: Path, pack_dir: Path, private_dir: Path, opts: Options, report: Report,
                      work_root: Path | None = None) -> BuildResult:
    report(2, "Checking the video")
    try:
        info = probe(src)
    except MediaError as exc:
        raise PipelineError("This file doesn't look like a playable video.") from exc
    if info["duration"] < 30:
        raise PipelineError("The video is too short. Record at least 1 minute (3 to 5 minutes is best).")
    if info["duration"] > 20 * 60:
        raise PipelineError("The video is longer than 20 minutes. Trim it to 3 to 5 minutes.")
    if min(info["width"], info["height"]) < 360:
        raise PipelineError("The video resolution is too low. Record at 720p or 1080p.")

    work_root = work_root or src.parent
    with tempfile.TemporaryDirectory(dir=work_root, prefix="work-") as tmp:
        tmp_dir = Path(tmp)
        norm = tmp_dir / "normalized.mp4"
        report(5, "Converting the video")
        normalize_video(src, norm, opts.fps, opts.max_height)

        try:
            detector = L.make_detector(opts.model_path)
        except FileNotFoundError as exc:
            raise PipelineError(f"Server setup problem: {exc}") from exc
        try:
            an = analyse_video(norm, detector, opts.fps, report)
        finally:
            detector.close()

        valid_ratio = float(an.valid.mean())
        multi_ratio = float((an.faces > 1).mean())
        if multi_ratio > 0.2:
            raise PipelineError("More than one face appears in the video. Record with only you in the frame.")
        if valid_ratio < 0.6:
            raise PipelineError(
                "Your face wasn't found clearly in enough of the video. Face the camera with even lighting."
            )

        # A video joined from several clips: build only from the best clip and any that match it
        shot = choose_shots(an, find_shots(an))
        an.valid = an.valid & shot.use
        if shot.used < shot.shots:
            log.info("Using %d of %d shots (main %s)", shot.used, shot.shots, shot.main)

        report(57, "Choosing the idle, listening and speaking loops")
        # Loops can't be longer than the longest stretch of usable frames (a clip may be only a few seconds)
        run = longest_run(an.valid)
        loop_len = min(int(opts.loop_seconds * opts.fps), max(int(2 * opts.fps), run - 2))
        idle = _window_from_range(an, opts.idle_range, "idle") if opts.idle_range else best_window(an, loop_len, 3.0)
        if idle is None:
            raise PipelineError("No calm section was found for the idle loop. Include 30 seconds of a calm idle pose.")
        if opts.listen_range:
            listen = _window_from_range(an, opts.listen_range, "listening")
        else:
            listen = best_window(an, loop_len, 1.0, exclude=idle) or idle
        talk = talk_window(an, min(int(8.0 * opts.fps), max(int(2 * opts.fps), run - 2))) or idle

        anchors = canonical_anchors(an)
        geo = patch_geometry(an, anchors)
        mask = soft_mask(geo)
        picked = select_mouth_frames(an, opts.max_patches)
        idle_order = ping_pong(list(range(*idle)))
        listen_order = ping_pong(list(range(*listen)))
        idle_m = loop_transforms(an, *idle, anchors)
        listen_m = loop_transforms(an, *listen, anchors)
        talk_order = ping_pong(list(range(*talk)))
        talk_m = loop_transforms(an, *talk, anchors)
        still = still_frame(an)

        # Pass 2: read the frames we need
        report(62, "Cutting your mouth images and loops")
        need_loop = set(range(*idle)) | set(range(*listen)) | set(range(*talk))
        need_patch = set(picked)
        loop_jpegs: dict[int, bytes] = {}
        patches: dict[int, np.ndarray] = {}
        still_img = None
        cap = cv2.VideoCapture(str(norm))
        i = 0
        last = max(need_loop | need_patch | {still})
        try:
            while i <= last:
                ok, frame = cap.read()
                if not ok:
                    break
                if i in need_loop:
                    ok_enc, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 93])
                    if ok_enc:
                        loop_jpegs[i] = buf.tobytes()
                if i in need_patch:
                    patches[i] = warp_patch(frame, frame_transform(an.pts[i], anchors), geo)
                if i == still:
                    still_img = frame.copy()  # full quality, not the loop's JPEG
                i += 1
        finally:
            cap.release()
        missing = [k for k in need_loop if k not in loop_jpegs]
        if missing or still_img is None:
            raise PipelineError("Some frames of the video could not be read. Try exporting the video again.")

        # The mouth images go on the still picture, so match their colour to its skin
        ref_patches = [warp_patch(still_img, frame_transform(an.pts[still], anchors), geo)]
        if ref_patches:
            ring = skin_ring(mask)
            stats = [_masked_stats(cv2.cvtColor(p, cv2.COLOR_BGR2LAB).astype(np.float32), ring) for p in ref_patches]
            ref_mu = np.mean([s[0] for s in stats], axis=0)
            ref_sd = np.mean([s[1] for s in stats], axis=0)
        else:
            ref_mu = ref_sd = None
        ordered = [f for f in picked if f in patches]
        # Blend every mouth image into the still picture's lower face, so its edges match it exactly
        still_patch = ref_patches[0]
        patch_imgs = [soften(blend_into(color_match(patches[f], mask, ref_mu) if ref_mu is not None else patches[f],
                                        still_patch, mask))
                      for f in ordered]

        stage = tmp_dir / "pack"
        stage.mkdir()
        report(72, "Packing the mouth images")
        sheet_names, places = build_sheets(patch_imgs, mask, geo, stage)

        report(78, "Encoding the idle and listening loops")
        h, w = an.height, an.width

        def frames_for(order: list[int]):
            for k in order:
                yield cv2.imdecode(np.frombuffer(loop_jpegs[k], dtype=np.uint8), cv2.IMREAD_COLOR)

        # Higher quality than the default so the face around the mouth isn't blurrier than the mouth images
        encode_frames(frames_for(idle_order), w, h, opts.fps, stage / "idle.mp4", crf=20)
        encode_frames(frames_for(listen_order), w, h, opts.fps, stage / "listen.mp4", crf=20)
        encode_frames(frames_for(talk_order), w, h, opts.fps, stage / "talk.mp4", crf=20)
        poster = cv2.imdecode(np.frombuffer(loop_jpegs[idle[0]], dtype=np.uint8), cv2.IMREAD_COLOR)
        cv2.imwrite(str(stage / "poster.jpg"), poster, [cv2.IMWRITE_JPEG_QUALITY, 88])
        cv2.imwrite(str(stage / "still.jpg"), still_img, [cv2.IMWRITE_JPEG_QUALITY, 95])

        def canon_to_frame(m: np.ndarray) -> list[float]:
            inv = cv2.invertAffineTransform(m)
            # Canvas setTransform(a, b, c, d, e, f): x' = a*x + c*y + e ; y' = b*x + d*y + f
            return [round(float(v), 4) for v in (inv[0, 0], inv[1, 0], inv[0, 1], inv[1, 1], inv[0, 2], inv[1, 2])]

        idle_seq = [canon_to_frame(idle_m[k - idle[0]]) for k in idle_order]
        listen_seq = [canon_to_frame(listen_m[k - listen[0]]) for k in listen_order]
        talk_seq = [canon_to_frame(talk_m[k - talk[0]]) for k in talk_order]

        mouth_ok = an.valid & ~np.isnan(an.open)
        q = np.linspace(0, 100, 21)
        # Where the lips and chin sit in each mouth image, and how the lower lip and chin move as the mouth
        # opens (a straight-line fit), so the browser can glide the jaw smoothly between images
        jaw = [jaw_points(an.pts[f], frame_transform(an.pts[f], anchors), geo) for f in ordered]
        opens = np.array([an.open[f] for f in ordered])
        lower_fit = np.polyfit(opens, [j[1] for j in jaw], 1)
        chin_fit = np.polyfit(opens, [j[2] for j in jaw], 1)
        manifest = {
            "version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "fps": opts.fps,
            "frame": {"w": w, "h": h},
            "patch": {"x0": geo.x0, "y0": geo.y0, "w": geo.w, "h": geo.h},
            "sheets": sheet_names,
            # Each item: [sheet index, x, y, mouth openness, mouth width, upper lip y, lower lip y, chin y]
            # (openness/width are / eye distance; lip and chin heights are patch pixels)
            "items": [
                [s, x, y, round(float(an.open[f]), 4), round(float(an.width_m[f]), 4),
                 round(j[0], 1), round(j[1], 1), round(j[2], 1)]
                for (s, x, y), f, j in zip(places, ordered, jaw)
            ],
            # Lower lip and chin height for a given openness: [slope, intercept]
            "jaw": {"lower_lip": [round(float(v), 3) for v in lower_fit],
                    "chin": [round(float(v), 3) for v in chin_fit]},
            # The steady posture: one straight-on picture and where the face is in it (canonical -> frame)
            "still": {"src": "still.jpg", "m": canon_to_frame(frame_transform(an.pts[still], anchors)),
                      "t": round(still / opts.fps, 2), "face": still_face(an.pts[still])},
            "stats": {
                "open_q": [round(float(v), 4) for v in np.percentile(an.open[mouth_ok], q)],
                "width_q": [round(float(v), 4) for v in np.percentile(an.width_m[mouth_ok], q)],
            },
            "loops": {
                "idle": {"src": "idle.mp4", "frames": len(idle_order), "m": idle_seq},
                "listen": {"src": "listen.mp4", "frames": len(listen_order), "m": listen_seq},
                # Played while the avatar speaks (head movement from your own video)
                "talk": {"src": "talk.mp4", "frames": len(talk_order), "m": talk_seq},
            },
            "poster": "poster.jpg",
        }
        (stage / "manifest.json").write_text(json.dumps(manifest, separators=(",", ":")))

        # Voice sample for cloning (from the original upload, best quality)
        report(90, "Preparing a voice sample for cloning")
        voice_ok = False
        if info["has_audio"]:
            try:
                analysis_wav = tmp_dir / "audio16k.wav"
                extract_audio(src, analysis_wav, sample_rate=16000)
                wav, sr = read_wav_mono(analysis_wav)
                start = pick_voice_window(wav, sr)
                if start is not None:
                    private_dir.mkdir(parents=True, exist_ok=True)
                    extract_audio(src, private_dir / "voice_sample.wav", sample_rate=44100, start=start, duration=15.0)
                    voice_ok = True
            except MediaError:
                log.warning("Voice sample extraction failed", exc_info=True)

        # Swap the new pack in atomically
        report(96, "Publishing the avatar pack")
        pack_dir.parent.mkdir(parents=True, exist_ok=True)
        old = pack_dir.with_name(pack_dir.name + ".old")
        if old.exists():
            shutil.rmtree(old)
        if pack_dir.exists():
            pack_dir.rename(old)
        shutil.move(str(stage), str(pack_dir))
        if old.exists():
            shutil.rmtree(old, ignore_errors=True)

    pack_bytes = sum(p.stat().st_size for p in pack_dir.iterdir() if p.is_file())
    return BuildResult(
        duration=info["duration"],
        patch_count=len(ordered),
        pack_bytes=pack_bytes,
        idle_window=(idle[0] / opts.fps, idle[1] / opts.fps),
        listen_window=(listen[0] / opts.fps, listen[1] / opts.fps),
        talk_window=(talk[0] / opts.fps, talk[1] / opts.fps),
        valid_ratio=valid_ratio,
        voice_sample=voice_ok,
        still_time=still / opts.fps,
        shots=shot.shots,
        shots_used=shot.used,
        main_shot=(shot.main[0] / opts.fps, shot.main[1] / opts.fps),
    )


# ---------------------------------------------------------------- RQ entry point


def process_avatar(avatar_id: str) -> None:
    """Background job: build the avatar pack and record the result on the avatar row."""
    from app.config import get_settings
    from app.db import session_scope
    from app.models import Avatar

    settings = get_settings()
    with session_scope() as db:
        avatar = db.get(Avatar, avatar_id)
        if avatar is None:
            log.warning("Avatar %s no longer exists", avatar_id)
            return
        src = Path(avatar.source_path)
        opts = Options(
            fps=settings.processing_fps,
            max_height=settings.max_frame_height,
            max_patches=settings.max_mouth_patches,
            idle_range=(avatar.idle_start, avatar.idle_end) if avatar.idle_start is not None else None,
            listen_range=(avatar.listen_start, avatar.listen_end) if avatar.listen_start is not None else None,
            model_path=settings.face_model_path,
        )
        avatar.status, avatar.progress, avatar.message = "processing", 1, "Starting"

    last = {"t": 0.0}

    def report(progress: int, message: str) -> None:
        now = time.monotonic()
        if now - last["t"] < 1.0 and progress < 95:
            return
        last["t"] = now
        with session_scope() as db:
            row = db.get(Avatar, avatar_id)
            if row is not None:
                row.progress = max(0, min(99, int(progress)))
                row.message = message[:500]

    try:
        if not src.exists():
            raise PipelineError("The uploaded video file is missing. Upload it again.")
        result = build_avatar_pack(
            src,
            settings.avatars_dir / avatar_id / "pack",
            settings.private_dir / avatar_id,
            opts,
            report,
            work_root=settings.data_dir,
        )
    except PipelineError as exc:
        log.info("Avatar %s failed: %s", avatar_id, exc)
        _finish(avatar_id, "failed", str(exc))
        return
    except Exception as exc:  # noqa: BLE001
        log.error("Avatar %s crashed:\n%s", avatar_id, traceback.format_exc())
        _finish(avatar_id, "failed", f"Processing failed unexpectedly ({type(exc).__name__}). Check the worker logs.")
        return

    note = f"Ready: {result.patch_count} mouth images; still picture at {result.still_time:.1f}s"
    if result.shots > 1:
        note += (f"; the video has {result.shots} separate clips: built from the clip at "
                 f"{result.main_shot[0]:.0f}-{result.main_shot[1]:.0f}s"
                 + (f" and {result.shots_used - 1} matching one(s)" if result.shots_used > 1 else ""))
    note += (f"; idle loop {result.idle_window[0]:.0f}-{result.idle_window[1]:.0f}s, "
             f"listening loop {result.listen_window[0]:.0f}-{result.listen_window[1]:.0f}s, "
             f"speaking movement {result.talk_window[0]:.0f}-{result.talk_window[1]:.0f}s")
    if not result.voice_sample:
        note += "; no voice sample (the video has no usable audio)"
    if not settings.keep_source_video:
        shutil.rmtree(src.parent, ignore_errors=True)
        note += "; original video deleted"
    _finish(avatar_id, "ready", note, result, source_deleted=not settings.keep_source_video)


def _finish(avatar_id: str, status: str, message: str, result: BuildResult | None = None,
            source_deleted: bool = False) -> None:
    from app.db import session_scope
    from app.models import Avatar

    with session_scope() as db:
        avatar = db.get(Avatar, avatar_id)
        if avatar is None:
            return
        if source_deleted:
            avatar.source_path = ""
        avatar.status = status
        avatar.message = message[:1000]
        avatar.progress = 100 if status == "ready" else avatar.progress
        if result is not None:
            avatar.duration_seconds = result.duration
            avatar.patch_count = result.patch_count
            avatar.pack_bytes = result.pack_bytes
