"""Live debug pose overlay renderer (zones, bboxes, 17-keypoint skeleton, ankles, state HUD)."""

from __future__ import annotations

from collections.abc import Sequence

import cv2
import numpy as np
from numpy.typing import NDArray

from hearthguard_core.privacy import blur_faces_in_frame
from hearthguard_core.schemas import CameraState, ZonePolygon, ZoneType
from hearthguard_vision.pipeline import CameraPipelineResult

# Standard COCO 17-keypoint skeleton edges
_COCO_EDGES: tuple[tuple[int, int], ...] = (
    (0, 1),
    (0, 2),
    (1, 3),
    (2, 4),
    (5, 6),
    (5, 7),
    (7, 9),
    (6, 8),
    (8, 10),
    (5, 11),
    (6, 12),
    (11, 12),
    (11, 13),
    (13, 15),
    (12, 14),
    (14, 16),
)

_ZONE_COLORS_BGR: dict[ZoneType, tuple[int, int, int]] = {
    ZoneType.BED: (220, 150, 60),
    ZoneType.COUCH_CHAIR: (190, 140, 90),
    ZoneType.SEATING: (252, 132, 192),
    ZoneType.EXIT_DOORWAY: (80, 200, 120),
    ZoneType.BATHROOM_DOOR: (200, 120, 220),
    ZoneType.ENTRY_DOOR: (80, 220, 220),
    ZoneType.FLOOR: (160, 160, 160),
}


def render_pose_overlay_bgr(
    frame_bgr: NDArray[np.uint8],
    result: CameraPipelineResult,
    *,
    camera_state: CameraState,
    zones: Sequence[ZonePolygon] = (),
    blur_faces: bool = True,
) -> NDArray[np.uint8]:
    """Render an annotated debug frame with zones, COCO skeleton, ground contact, and HUD."""
    if blur_faces:
        blurred_once = blur_faces_in_frame(frame_bgr, result.tracks)
        canvas = blur_faces_in_frame(blurred_once, result.inference.persons)
    else:
        canvas = frame_bgr.copy()
    h, w = canvas.shape[:2]

    # 1. Draw configured zone polygons
    for z in zones:
        pts = np.array([[int(p.x * w), int(p.y * h)] for p in z.points], dtype=np.int32)
        color = _ZONE_COLORS_BGR.get(z.zone_type, (180, 180, 180))
        cv2.polylines(canvas, [pts], isClosed=True, color=color, thickness=2)
        cv2.putText(
            canvas,
            z.zone_type.value,
            (int(pts[0][0]) + 4, max(14, int(pts[0][1]) + 14)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.42,
            color,
            1,
            cv2.LINE_AA,
        )

    # 2. Draw tracks, keypoints, skeleton edges, and ground-contact ankle markers
    for tr in result.tracks:
        feat = result.features.get(tr.track_id)
        zone = result.zones.get(tr.track_id)
        is_down = feat is not None and (feat.is_horizontal_collapsed or feat.is_low_or_seated)
        box_color = (40, 60, 240) if is_down else (60, 220, 90)

        x1, y1 = int(tr.bbox.x1 * w), int(tr.bbox.y1 * h)
        x2, y2 = int(tr.bbox.x2 * w), int(tr.bbox.y2 * h)
        cv2.rectangle(canvas, (x1, y1), (x2, y2), box_color, 2)

        label = f"ID:{tr.track_id}"
        if feat is not None:
            label += f" ang={feat.torso_angle_deg:.0f} fs={feat.torso_foreshortening_ratio:.2f}"
        if zone is not None:
            label += f" [{zone.primary_zone.value}]"
        cv2.putText(
            canvas,
            label,
            (x1, max(14, y1 - 6)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.42,
            box_color,
            1,
            cv2.LINE_AA,
        )

        if tr.pose is not None:
            kps = tr.pose.keypoints
            for a, b in _COCO_EDGES:
                if kps[a].confidence >= 0.25 and kps[b].confidence >= 0.25:
                    pa = (int(kps[a].x * w), int(kps[a].y * h))
                    pb = (int(kps[b].x * w), int(kps[b].y * h))
                    cv2.line(canvas, pa, pb, (255, 220, 80), 2)
            for kp in kps:
                if kp.confidence >= 0.25:
                    cv2.circle(canvas, (int(kp.x * w), int(kp.y * h)), 3, (0, 255, 255), -1)

        if zone is not None:
            gx, gy = int(zone.ground_contact.x * w), int(zone.ground_contact.y * h)
            cv2.drawMarker(canvas, (gx, gy), (255, 80, 255), cv2.MARKER_CROSS, 10, 2)

    # 3. Top status HUD bar
    cv2.rectangle(canvas, (0, 0), (w, 24), (20, 20, 24), -1)
    hud = (
        f"cam={result.camera_id} state={camera_state.value} "
        f"persons={len(result.tracks)} infer={result.inference.inference_ms:.1f}ms"
    )
    cv2.putText(
        canvas,
        hud,
        (8, 17),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.48,
        (235, 240, 245),
        1,
        cv2.LINE_AA,
    )
    return canvas


def encode_overlay_jpeg(overlay_bgr: NDArray[np.uint8], *, quality: int = 80) -> bytes:
    ok, buf = cv2.imencode(".jpg", overlay_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("Failed to encode debug overlay JPEG")
    return bytes(buf.tobytes())
