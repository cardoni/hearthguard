"""Privacy helpers: mandatory face blurring before media persistence or VLM egress."""

from __future__ import annotations

import base64
from collections.abc import Sequence

import cv2
import numpy as np
from numpy.typing import NDArray

from hearthguard_core.schemas import BoundingBox, TrackedPerson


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
    persons: Sequence[TrackedPerson],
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
    persons: Sequence[TrackedPerson],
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
