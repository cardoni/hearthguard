"""Tests for dt-aware ByteTrack, static TV/poster rejection, and SpatialFloorCluster immunity."""

from __future__ import annotations

from hearthguard_core.schemas import BoundingBox, ObjectDetection, TrackedPerson
from hearthguard_vision.tracker import (
    DtByteTracker,
    SpatialFloorClusterTracker,
    StaticFalsePositiveFilter,
)


def _det(x1: float, y1: float, x2: float, y2: float, conf: float = 0.85) -> ObjectDetection:
    return ObjectDetection(
        class_id=0,
        class_name="person",
        confidence=conf,
        bbox=BoundingBox(x1=x1, y1=y1, x2=x2, y2=y2),
    )


def test_dt_bytetrack_handles_5fps_motion_and_stage2_low_conf_occlusion() -> None:
    tracker = DtByteTracker(high_conf_thresh=0.50, low_conf_thresh=0.20, max_lost_sec=3.0)
    t0 = 1_000_000

    # Walk right at 5 fps
    tr1 = tracker.update([_det(0.20, 0.30, 0.30, 0.70, conf=0.90)], t0)
    assert len(tr1) == 1
    tid = tr1[0].track_id

    tr2 = tracker.update([_det(0.23, 0.30, 0.33, 0.70, conf=0.88)], t0 + 200)
    assert len(tr2) == 1 and tr2[0].track_id == tid

    # Brief occlusion drops detection confidence below high_conf (0.30) -> Stage-2 keeps same track!
    tr3 = tracker.update([_det(0.26, 0.32, 0.36, 0.71, conf=0.30)], t0 + 400)
    assert len(tr3) == 1 and tr3[0].track_id == tid

    # 1.2s dropout -> track survives (< max_lost_sec) and re-associates
    tr4 = tracker.update([_det(0.29, 0.32, 0.39, 0.71, conf=0.82)], t0 + 1600)
    assert len(tr4) == 1 and tr4[0].track_id == tid


def test_spatial_floor_cluster_survives_track_id_flicker() -> None:
    clusters = SpatialFloorClusterTracker(spatial_match_radius=0.16, max_gap_sec=75.0)
    t0 = 10_000
    floor_box = BoundingBox(x1=0.40, y1=0.70, x2=0.68, y2=0.84)

    c1 = clusters.record_down_observation(
        track_id=1,
        bbox=floor_box,
        timestamp_ms=t0,
        is_tier1_candidate=True,
        is_actively_recovering=False,
    )
    # 10s later, ByteTrack assigns a completely new track_id=42 at almost the same floor spot
    shifted_box = BoundingBox(x1=0.41, y1=0.71, x2=0.69, y2=0.85)
    c2 = clusters.record_down_observation(
        track_id=42,
        bbox=shifted_box,
        timestamp_ms=t0 + 10_000,
        is_tier1_candidate=True,
        is_actively_recovering=False,
    )

    assert c2.cluster_id == c1.cluster_id
    assert c2.down_duration_sec(t0 + 10_000) == 10.0
    assert c2.tier1_duration_sec(t0 + 10_000) == 10.0
    assert {1, 42}.issubset(c2.associated_track_ids)


def test_static_filter_rejects_tv_actor_and_poster_but_keeps_fallen_human() -> None:
    sf = StaticFalsePositiveFilter(reject_sec=60.0, max_jitter=0.008)
    tv_box = BoundingBox(x1=0.65, y1=0.10, x2=0.95, y2=0.45)

    tv_person = TrackedPerson(
        track_id=1,
        bbox=BoundingBox(x1=0.70, y1=0.18, x2=0.90, y2=0.38),
        confidence=0.85,
    )
    assert sf.filter_tracks([tv_person], [tv_box], timestamp_ms=1000) == []

    # Poster stays perfectly frozen from first sight -> rejected after 60s
    poster = TrackedPerson(
        track_id=2,
        bbox=BoundingBox(x1=0.10, y1=0.15, x2=0.20, y2=0.40),
        confidence=0.75,
    )
    assert len(sf.filter_tracks([poster], [], timestamp_ms=0)) == 1
    assert sf.filter_tracks([poster], [], timestamp_ms=65_000) == []

    # Human walks first, then lies motionless for 70s -> NEVER rejected!
    walk_start = TrackedPerson(
        track_id=3,
        bbox=BoundingBox(x1=0.30, y1=0.40, x2=0.40, y2=0.80),
        confidence=0.90,
    )
    walk_moved = TrackedPerson(
        track_id=3,
        bbox=BoundingBox(x1=0.45, y1=0.70, x2=0.68, y2=0.84),
        confidence=0.88,
    )
    assert len(sf.filter_tracks([walk_start], [], timestamp_ms=0)) == 1
    assert len(sf.filter_tracks([walk_moved], [], timestamp_ms=2_000)) == 1
    assert len(sf.filter_tracks([walk_moved], [], timestamp_ms=75_000)) == 1
