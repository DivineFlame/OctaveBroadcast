"""Face landmark detection (MediaPipe Face Landmarker, 478 points)."""
from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

import numpy as np

# MediaPipe face mesh indices used by the pipeline
EYE_L_OUT = 33
EYE_R_OUT = 263
NOSE_TIP = 1
MOUTH_L = 61
MOUTH_R = 291
LIP_UP_IN = 13
LIP_LO_IN = 14
LIP_UP_OUT = 0
LIP_LO_OUT = 17
CHIN = 152
FACE_L = 234
FACE_R = 454
LIPS_OUTER = [61, 146, 91, 181, 84, 17, 314, 405, 321, 375, 291, 409, 270, 269, 267, 0, 37, 39, 40, 185]
NUM_POINTS = 478


class Detector(Protocol):
    def detect(self, frame_bgr: np.ndarray, timestamp_ms: int) -> tuple[np.ndarray | None, int]:
        """Return (points[478,2] in pixels for the main face, number of faces found)."""

    def close(self) -> None: ...


class MediaPipeDetector:
    def __init__(self, model_path: str) -> None:
        from pathlib import Path

        if not Path(model_path).exists():
            raise FileNotFoundError(
                f"Face landmarker model not found at {model_path}. It is downloaded during the Docker build; "
                "set FACE_LANDMARKER_MODEL if you keep it elsewhere."
            )
        from mediapipe.tasks.python import vision
        from mediapipe.tasks.python.core.base_options import BaseOptions

        options = vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=model_path),
            running_mode=vision.RunningMode.VIDEO,
            num_faces=2,
            min_face_detection_confidence=0.5,
            min_face_presence_confidence=0.5,
            min_tracking_confidence=0.5,
        )
        self._landmarker = vision.FaceLandmarker.create_from_options(options)

    def detect(self, frame_bgr: np.ndarray, timestamp_ms: int) -> tuple[np.ndarray | None, int]:
        import cv2
        import mediapipe as mp

        h, w = frame_bgr.shape[:2]
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        result = self._landmarker.detect_for_video(image, int(timestamp_ms))
        faces = result.face_landmarks or []
        if not faces:
            return None, 0
        # Main face = the largest one
        def size(face) -> float:
            xs = [p.x for p in face]
            ys = [p.y for p in face]
            return (max(xs) - min(xs)) * (max(ys) - min(ys))

        main = max(faces, key=size)
        pts = np.array([[p.x * w, p.y * h] for p in main], dtype=np.float32)
        return pts, len(faces)

    def close(self) -> None:
        self._landmarker.close()


DetectorFactory = Callable[[], Detector]
_factory: DetectorFactory | None = None


def set_detector_factory(factory: DetectorFactory | None) -> None:
    """Tests use this to plug in a synthetic detector."""
    global _factory
    _factory = factory


def make_detector(model_path: str) -> Detector:
    if _factory is not None:
        return _factory()
    return MediaPipeDetector(model_path)
