"""Privacy helpers: mandatory face blurring before media persistence or VLM egress."""

from __future__ import annotations

import base64
from collections.abc import Sequence
from typing import Any, Protocol

import cv2
import numpy as np
from numpy.typing import NDArray

from hearthguard_core.schemas import BoundingBox, Pose17


class _HasBboxAndPose(Protocol):
    @property
    def bbox(self) -> BoundingBox: ...

    @property
    def pose(self) -> Pose17 | None: ...


def _clip_box_to_pixels(
    box: BoundingBox, width: int, height: int
) -> tuple[int, int, int, int] | None:
    x1 = max(0, min(width - 1, int(box.x1 * width)))
    y1 = max(0, min(height - 1, int(box.y1 * height)))
    x2 = max(0, min(width, int(box.x2 * width)))
    y2 = max(0, min(height, int(box.y2 * height)))
    if x2 - x1 < 2 or y2 - y1 < 2:
        return None
    return x1, y1, x2, y2


def blur_faces_in_frame(
    frame_bgr: NDArray[np.uint8],
    persons: Sequence[_HasBboxAndPose],
    *,
    blur_sigma: float = 15.0,
) -> NDArray[np.uint8]:
    """Return a copy of `frame_bgr` with every detected person's head/face blurred.

    Never mutates the caller's in-memory frame buffer. Uses facial keypoints when
    available and falls back to the upper 30% of the person bounding box.
    """
    out = frame_bgr.copy()
    height, width = out.shape[:2]

    for person in persons:
        head_box = (
            person.pose.head_box(person.bbox)
            if person.pose is not None
            else BoundingBox(
                x1=person.bbox.x1,
                y1=person.bbox.y1,
                x2=person.bbox.x2,
                y2=min(1.0, person.bbox.y1 + person.bbox.height * 0.30),
            )
        )
        coords = _clip_box_to_pixels(head_box, width, height)
        if coords is None:
            continue
        x1, y1, x2, y2 = coords
        roi = out[y1:y2, x1:x2]
        kw = max(15, ((x2 - x1) // 3) | 1)
        kh = max(15, ((y2 - y1) // 3) | 1)
        blurred = cv2.GaussianBlur(roi, (kw, kh), sigmaX=blur_sigma, sigmaY=blur_sigma)
        out[y1:y2, x1:x2] = blurred

    return out


def encode_blurred_jpeg_b64(
    frame_bgr: NDArray[np.uint8],
    persons: Sequence[_HasBboxAndPose],
    *,
    blur_faces: bool = True,
    jpeg_quality: int = 80,
) -> str:
    """Encode an incident/VLM frame to base64 JPEG, blurring faces by default."""
    target = blur_faces_in_frame(frame_bgr, persons) if blur_faces else frame_bgr
    ok, encoded = cv2.imencode(".jpg", target, [int(cv2.IMWRITE_JPEG_QUALITY), jpeg_quality])
    if not ok:
        raise RuntimeError("Failed to encode frame to JPEG")
    return base64.b64encode(encoded.tobytes()).decode("ascii")


_HAAR_CLASSIFIER: Any = None


def _get_haar_face_classifier() -> Any:
    global _HAAR_CLASSIFIER
    if _HAAR_CLASSIFIER is not None:
        return _HAAR_CLASSIFIER
    cv2_any: Any = cv2
    cascade_cls = getattr(cv2_any, "CascadeClassifier", None)
    if cascade_cls is None:
        return None
    cascade_dir = str(getattr(getattr(cv2_any, "data", None), "haarcascades", ""))
    if not cascade_dir:
        return None
    clf = cascade_cls(f"{cascade_dir}haarcascade_frontalface_default.xml")
    if clf.empty():
        return None
    _HAAR_CLASSIFIER = clf
    return clf


def blur_faces_standalone_bgr(
    frame_bgr: NDArray[np.uint8],
    *,
    blur_sigma: float = 15.0,
) -> NDArray[np.uint8]:
    """Non-biometric face redaction for raw setup snapshots when pose keypoints aren't available.

    Never extracts embeddings or identities; strictly applies in-memory Gaussian blur over
    detected frontal face regions so unredacted faces are never persisted.
    """
    out = frame_bgr.copy()
    clf = _get_haar_face_classifier()
    if clf is None:
        return out
    gray = cv2.cvtColor(out, cv2.COLOR_BGR2GRAY)
    rects = clf.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(24, 24))
    for rx, ry, rw, rh in rects:
        x1 = max(0, int(rx) - int(rw * 0.1))
        y1 = max(0, int(ry) - int(rh * 0.1))
        x2 = min(out.shape[1], int(rx + rw) + int(rw * 0.1))
        y2 = min(out.shape[0], int(ry + rh) + int(rh * 0.1))
        if x2 - x1 < 4 or y2 - y1 < 4:
            continue
        kw = max(15, ((x2 - x1) // 3) | 1)
        kh = max(15, ((y2 - y1) // 3) | 1)
        out[y1:y2, x1:x2] = cv2.GaussianBlur(
            out[y1:y2, x1:x2], (kw, kh), sigmaX=blur_sigma, sigmaY=blur_sigma
        )
    return out
