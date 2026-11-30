"""Tests for home-level occupancy coordinator: AWAY safety cap, VISIT_ACTIVE, bathroom dwell."""

from __future__ import annotations

from hearthguard_core.config import DetectionThresholds, HomeConfig
from hearthguard_core.schemas import (
    CameraState,
    HomeOccupancyState,
    TelemetryEvent,
    TelemetryEventType,
    ZoneType,
)
from hearthguard_vision.home_coordinator import HomeOccupancyCoordinator


def _zone_exit_event(camera_id: str, zone_type: ZoneType, ts_ms: int) -> TelemetryEvent:
    return TelemetryEvent(
        home_id="home_demo",
        camera_id=camera_id,
        room_name="hallway",
        timestamp_ms=ts_ms,
        event_type=TelemetryEventType.ZONE_TRANSITION,
        camera_state=CameraState.ACTIVE,
        zone_type=zone_type,
        details={"direction": "exited_frame_via_doorway"},
    )


def _occ(coord: HomeOccupancyCoordinator) -> HomeOccupancyState:
    return coord.state


def test_away_transition_safety_cap_and_motion_restore() -> None:
    cfg = HomeConfig(
        home_id="home_demo",
        display_name="Demo Residence",
        thresholds=DetectionThresholds(away_confirm_silence_sec=180.0, away_max_inferred_hours=6.0),
    )
    coord = HomeOccupancyCoordinator(cfg)
    t0 = 1_000_000

    # Resident exits via entry_door
    coord.ingest_camera_observation(
        camera_id="cam_entry",
        room_name="entry",
        active_person_count=0,
        camera_events=[_zone_exit_event("cam_entry", ZoneType.ENTRY_DOOR, t0)],
        timestamp_ms=t0,
    )
    assert _occ(coord) == HomeOccupancyState.HOME_OCCUPIED

    # After 3 minutes of zero interior motion -> AWAY
    evs = coord.tick(t0 + 185_000)
    assert _occ(coord) == HomeOccupancyState.AWAY
    assert any(e.event_type == TelemetryEventType.HOME_OCCUPANCY_CHANGED for e in evs)

    # After 6h safety cap -> AWAY_CHECKIN_DUE emitted so home is never silently blind indefinitely
    evs_cap = coord.tick(t0 + 185_000 + int(6.1 * 3_600_000))
    assert any(e.event_type == TelemetryEventType.AWAY_CHECKIN_DUE for e in evs_cap)

    # Interior motion immediately returns to HOME_OCCUPIED
    coord.ingest_camera_observation(
        camera_id="cam_living",
        room_name="living_room",
        active_person_count=1,
        camera_events=[],
        timestamp_ms=t0 + 185_000 + int(6.2 * 3_600_000),
    )
    assert _occ(coord) == HomeOccupancyState.HOME_OCCUPIED


def test_visit_active_logs_caregiver_visit_and_suspends_solo_bathroom_dwell() -> None:
    cfg = HomeConfig(
        home_id="home_demo",
        display_name="Demo Residence",
        thresholds=DetectionThresholds(bathroom_max_minutes=30.0),
    )
    coord = HomeOccupancyCoordinator(cfg)
    t0 = 2_000_000

    # 2 concurrent persons detected -> VISIT_ACTIVE
    coord.ingest_camera_observation(
        camera_id="cam_living",
        room_name="living_room",
        active_person_count=2,
        camera_events=[],
        timestamp_ms=t0,
    )
    assert _occ(coord) == HomeOccupancyState.VISIT_ACTIVE

    # Entering bathroom during VISIT_ACTIVE does NOT fire solo bathroom dwell alert
    coord.ingest_camera_observation(
        camera_id="cam_hall",
        room_name="hallway",
        active_person_count=1,
        camera_events=[_zone_exit_event("cam_hall", ZoneType.BATHROOM_DOOR, t0 + 60_000)],
        timestamp_ms=t0 + 60_000,
    )
    evs_mid = coord.tick(t0 + 45 * 60_000)
    assert not any(e.event_type == TelemetryEventType.BATHROOM_DWELL_ALERT for e in evs_mid)

    # Caregiver leaves via entry_door 90 minutes later -> completed visit logged!
    coord.ingest_camera_observation(
        camera_id="cam_entry",
        room_name="entry",
        active_person_count=1,
        camera_events=[_zone_exit_event("cam_entry", ZoneType.ENTRY_DOOR, t0 + 90 * 60_000)],
        timestamp_ms=t0 + 90 * 60_000,
    )
    assert _occ(coord) == HomeOccupancyState.HOME_OCCUPIED
    assert len(coord.completed_visits) == 1
    assert coord.completed_visits[0].duration_minutes == 90.0


def test_solo_bathroom_dwell_fires_and_clears_on_reappearance() -> None:
    cfg = HomeConfig(
        home_id="home_demo",
        display_name="Demo Residence",
        thresholds=DetectionThresholds(bathroom_max_minutes=40.0),
    )
    coord = HomeOccupancyCoordinator(cfg)
    t0 = 3_000_000

    coord.ingest_camera_observation(
        camera_id="cam_hall",
        room_name="hallway",
        active_person_count=0,
        camera_events=[_zone_exit_event("cam_hall", ZoneType.BATHROOM_DOOR, t0)],
        timestamp_ms=t0,
    )
    assert not any(
        e.event_type == TelemetryEventType.BATHROOM_DWELL_ALERT
        for e in coord.tick(t0 + 35 * 60_000)
    )
    evs = coord.tick(t0 + 41 * 60_000)
    assert any(e.event_type == TelemetryEventType.BATHROOM_DWELL_ALERT for e in evs)
