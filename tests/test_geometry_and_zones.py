"""Tests for perspective-safe zone geometry, 2D ground plane, and wide-angle lens tilt."""

from __future__ import annotations

import math

from hearthguard_core.schemas import (
    BoundingBox,
    Keypoint,
    Point2D,
    Pose17,
    ZonePolygon,
    ZoneType,
)
from hearthguard_vision.geometry import GroundPlaneCalibrator, ZoneClassifier, point_in_polygon


def _pose_with_hips_and_ankles(
    hip_x: float,
    hip_y: float,
    ankle_x: float,
    ankle_y: float,
    shoulder_y: float | None = None,
) -> Pose17:
    sy = shoulder_y if shoulder_y is not None else max(0.02, hip_y - 0.16)
    kps = [Keypoint(x=hip_x, y=sy, confidence=0.9) for _ in range(17)]
    kps[5] = Keypoint(x=hip_x - 0.03, y=sy, confidence=0.9)
    kps[6] = Keypoint(x=hip_x + 0.03, y=sy, confidence=0.9)
    kps[11] = Keypoint(x=hip_x - 0.02, y=hip_y, confidence=0.9)
    kps[12] = Keypoint(x=hip_x + 0.02, y=hip_y, confidence=0.9)
    kps[15] = Keypoint(x=ankle_x - 0.02, y=ankle_y, confidence=0.9)
    kps[16] = Keypoint(x=ankle_x + 0.02, y=ankle_y, confidence=0.9)
    return Pose17(keypoints=tuple(kps))


def test_doorway_and_bed_tests_use_ankles_not_hips() -> None:
    bed = ZonePolygon(
        zone_id="z_bed",
        name="Bed",
        zone_type=ZoneType.BED,
        points=[
            Point2D(x=0.20, y=0.35),
            Point2D(x=0.60, y=0.35),
            Point2D(x=0.60, y=0.65),
            Point2D(x=0.20, y=0.65),
        ],
    )
    bath_door = ZonePolygon(
        zone_id="z_bath",
        name="Bathroom Door",
        zone_type=ZoneType.BATHROOM_DOOR,
        points=[
            Point2D(x=0.70, y=0.65),
            Point2D(x=0.90, y=0.65),
            Point2D(x=0.90, y=0.90),
            Point2D(x=0.70, y=0.90),
        ],
    )
    cal = GroundPlaneCalibrator()
    classifier = ZoneClassifier([bed, bath_door], cal)

    # Standing IN FRONT OF the bed: hips project inside bed (y=0.55), ankles rest on floor (y=0.80)
    standing_pose = _pose_with_hips_and_ankles(hip_x=0.40, hip_y=0.55, ankle_x=0.40, ankle_y=0.80)
    standing_box = BoundingBox(x1=0.34, y1=0.34, x2=0.46, y2=0.82)
    z_stand = classifier.classify(standing_box, standing_pose, is_horizontal=False)
    assert z_stand.primary_zone == ZoneType.FLOOR
    assert not z_stand.on_elevated_furniture

    # Walking into bathroom doorway: ankles inside bath_door (0.80, 0.78), hips above polygon
    bath_pose = _pose_with_hips_and_ankles(hip_x=0.80, hip_y=0.55, ankle_x=0.80, ankle_y=0.78)
    bath_box = BoundingBox(x1=0.75, y1=0.35, x2=0.85, y2=0.80)
    z_bath = classifier.classify(bath_box, bath_pose, is_horizontal=False)
    assert z_bath.primary_zone == ZoneType.BATHROOM_DOOR
    assert ZoneType.BATHROOM_DOOR in z_bath.in_doorway_zones


def test_horizontal_person_on_floor_beside_bed_not_masked_as_bed() -> None:
    bed = ZonePolygon(
        zone_id="z_bed",
        name="Bed",
        zone_type=ZoneType.BED,
        points=[
            Point2D(x=0.10, y=0.40),
            Point2D(x=0.55, y=0.40),
            Point2D(x=0.55, y=0.70),
            Point2D(x=0.10, y=0.70),
        ],
    )
    cal = GroundPlaneCalibrator()
    classifier = ZoneClassifier([bed], cal)

    # Case A: Sleeping ON elevated bed (center well inside bed, bottom well above bed bottom edge)
    on_bed_box = BoundingBox(x1=0.18, y1=0.46, x2=0.48, y2=0.60)
    z_on_bed = classifier.classify(on_bed_box, None, is_horizontal=True)
    assert z_on_bed.primary_zone == ZoneType.BED
    assert z_on_bed.on_elevated_furniture

    # Case B: Fallen onto floor right below/beside bed (partial overlap near bottom edge, body on floor)
    beside_bed_box = BoundingBox(x1=0.25, y1=0.64, x2=0.62, y2=0.78)
    z_beside = classifier.classify(beside_bed_box, None, is_horizontal=True)
    assert z_beside.primary_zone == ZoneType.FLOOR
    assert not z_beside.on_elevated_furniture


def test_ground_plane_calibrator_learns_perspective_height_and_wide_angle_tilt() -> None:
    cal = GroundPlaneCalibrator()
    assert not cal.is_calibrated

    # Feed 16 upright walking samples across depth y in [0.5, 0.9] and x in [0.1, 0.9]
    # True standing height: H(y) = 0.10 + 0.45 * y; True barrel lean: tilt(x) = 40 * (x - 0.5)
    for i in range(16):
        x = 0.10 + 0.80 * (i / 15.0)
        y = 0.52 + 0.36 * ((i % 4) / 3.0)
        true_h = 0.10 + 0.45 * y
        true_tilt = 40.0 * (x - 0.5)
        cal.observe_standing(
            foot_point=Point2D(x=x, y=y),
            bbox_height=true_h,
            torso_len=true_h * 0.34,
            signed_torso_angle_deg=true_tilt,
        )

    assert cal.is_calibrated
    # Foreground height (y=0.88) should be noticeably larger than background height (y=0.52)
    h_near = cal.expected_standing_height(Point2D(x=0.5, y=0.88))
    h_far = cal.expected_standing_height(Point2D(x=0.5, y=0.52))
    assert h_near > h_far + 0.12

    # Wide-angle radial vertical lean learned accurately at x=0.90 (~+16 deg) vs x=0.10 (~-16 deg)
    tilt_right = cal.local_vertical_tilt_deg(Point2D(x=0.90, y=0.75))
    tilt_left = cal.local_vertical_tilt_deg(Point2D(x=0.10, y=0.75))
    assert math.isclose(tilt_right, 16.0, abs_tol=2.5)
    assert math.isclose(tilt_left, -16.0, abs_tol=2.5)


def test_seating_zone_does_not_suppress_a_horizontal_person() -> None:
    """Chairs are labeled places. Lying across one is still an open-floor fall."""
    chair = ZonePolygon(
        zone_id="z_chair",
        name="Kitchen/Dining Room Dining Chair",
        zone_type=ZoneType.SEATING,
        points=[
            Point2D(x=0.10, y=0.40),
            Point2D(x=0.55, y=0.40),
            Point2D(x=0.55, y=0.70),
            Point2D(x=0.10, y=0.70),
        ],
    )
    couch = ZonePolygon(
        zone_id="z_couch",
        name="Living Room Couch",
        zone_type=ZoneType.COUCH_CHAIR,
        points=list(chair.points),
    )
    cal = GroundPlaneCalibrator()
    on_surface = BoundingBox(x1=0.18, y1=0.46, x2=0.48, y2=0.60)

    on_chair = ZoneClassifier([chair], cal).classify(on_surface, None, is_horizontal=True)
    assert on_chair.primary_zone == ZoneType.FLOOR
    assert not on_chair.on_elevated_furniture

    on_couch = ZoneClassifier([couch], cal).classify(on_surface, None, is_horizontal=True)
    assert on_couch.primary_zone == ZoneType.COUCH_CHAIR
    assert on_couch.on_elevated_furniture


def test_point_in_polygon_basic() -> None:
    sq = ZonePolygon(
        zone_id="sq",
        name="Square",
        zone_type=ZoneType.FLOOR,
        points=[
            Point2D(x=0.2, y=0.2),
            Point2D(x=0.8, y=0.2),
            Point2D(x=0.8, y=0.8),
            Point2D(x=0.2, y=0.8),
        ],
    )
    assert point_in_polygon(Point2D(x=0.5, y=0.5), sq)
    assert not point_in_polygon(Point2D(x=0.1, y=0.5), sq)
