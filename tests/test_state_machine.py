"""Tests for per-camera state machine: FALL_EVENT, Tier-1/2 DOWN_STATE, recovery, WATCH, blind spot, VLM."""

from __future__ import annotations

from collections.abc import Sequence

from hearthguard_core.config import CameraConfig, DetectionThresholds
from hearthguard_core.schemas import (
    BoundingBox,
    CameraState,
    DownTier,
    Point2D,
    PowerSource,
    TelemetryEventType,
    TrackedPerson,
    ZoneType,
)
from hearthguard_vision.features import PostureFeatures
from hearthguard_vision.geometry import ZoneAssessment
from hearthguard_vision.inference.vlm import BudgetedVlmVerifier, VlmVerdict
from hearthguard_vision.state_machine import CameraStateMachine


def _cam_cfg(**thresh_overrides: float | bool | int) -> CameraConfig:
    thresholds = DetectionThresholds.model_validate(thresh_overrides)
    return CameraConfig(
        camera_id="cam_living",
        home_id="home_uncle",
        room_name="living_room",
        power_source=PowerSource.WIRED,
        thresholds=thresholds,
    )


def _state(sm: CameraStateMachine) -> CameraState:
    return sm.state


def _track(
    tid: int = 1, x1: float = 0.45, y1: float = 0.70, x2: float = 0.70, y2: float = 0.84
) -> TrackedPerson:
    return TrackedPerson(
        track_id=tid,
        bbox=BoundingBox(x1=x1, y1=y1, x2=x2, y2=y2),
        confidence=0.90,
    )


def _floor_zone(overlap: float = 0.0, doorway: tuple[ZoneType, ...] = ()) -> ZoneAssessment:
    return ZoneAssessment(
        primary_zone=doorway[0] if doorway else ZoneType.FLOOR,
        matched_zone_id=None,
        ground_contact=Point2D(x=0.55, y=0.84),
        furniture_overlap_ratio=overlap,
        in_doorway_zones=doorway,
        on_elevated_furniture=False,
    )


def _feat(
    *,
    tid: int = 1,
    ts: int = 0,
    rapid_fall: bool = False,
    horizontal: bool = False,
    low_or_seated: bool = False,
    upright: bool = False,
    recovering: bool = False,
) -> PostureFeatures:
    return PostureFeatures(
        track_id=tid,
        timestamp_ms=ts,
        torso_angle_deg=82.0 if horizontal else (40.0 if low_or_seated else 5.0),
        signed_raw_torso_angle_deg=82.0 if horizontal else 5.0,
        torso_foreshortening_ratio=0.35 if horizontal else 1.0,
        height_ratio=0.32 if (horizontal or low_or_seated) else 1.0,
        hip_height_ratio=0.18 if (horizontal or low_or_seated) else 0.55,
        bbox_aspect_ratio=1.6 if horizontal else 0.45,
        descent_vel_norm_per_sec=0.8 if rapid_fall else 0.0,
        recent_drop_ratio=0.45 if rapid_fall else 0.0,
        upward_recovery_vel_per_sec=0.12 if recovering else 0.0,
        pose_confidence=0.90,
        is_horizontal_collapsed=horizontal,
        is_low_or_seated=low_or_seated or horizontal,
        is_clearly_upright=upright,
        is_rapid_fall_event=rapid_fall,
        is_actively_recovering=recovering,
    )


def test_fall_event_incident_then_stood_back_up_keeps_incident_open() -> None:
    sm = CameraStateMachine(_cam_cfg(fall_event_confirm_sec=5.0, recovered_standing_sec=2.0))
    t0 = 100_000
    sm.on_motion_trigger(t0, "human")
    assert _state(sm) == CameraState.ACTIVE

    tr = _track(1)
    # Rapid fall observed at t0+1s -> immediately DOWN_SUSPECTED
    evs = sm.step(
        tracks=[tr],
        features_by_track={1: _feat(ts=t0 + 1000, rapid_fall=True, horizontal=True)},
        zones_by_track={1: _floor_zone()},
        timestamp_ms=t0 + 1000,
    )
    assert _state(sm) == CameraState.DOWN_SUSPECTED
    assert any(
        e.event_type == TelemetryEventType.FALL_SUSPECTED and e.down_tier == DownTier.FALL_EVENT
        for e in evs
    )

    # Confirm 5s later -> INCIDENT_TRIGGERED
    evs = sm.step(
        tracks=[tr],
        features_by_track={1: _feat(ts=t0 + 6200, horizontal=True)},
        zones_by_track={1: _floor_zone()},
        timestamp_ms=t0 + 6200,
    )
    assert _state(sm) == CameraState.INCIDENT
    assert any(e.event_type == TelemetryEventType.INCIDENT_TRIGGERED for e in evs)

    # Person stands back up after incident fired -> STOOD_BACK_UP emitted, INCIDENT stays open!
    sm.step(
        tracks=[tr],
        features_by_track={1: _feat(ts=t0 + 10_000, upright=True)},
        zones_by_track={1: _floor_zone()},
        timestamp_ms=t0 + 10_000,
    )
    evs = sm.step(
        tracks=[tr],
        features_by_track={1: _feat(ts=t0 + 12_500, upright=True)},
        zones_by_track={1: _floor_zone()},
        timestamp_ms=t0 + 12_500,
    )
    assert any(e.event_type == TelemetryEventType.STOOD_BACK_UP for e in evs)
    assert _state(sm) == CameraState.INCIDENT

    # Only explicit human ack resolves INCIDENT
    sm.resolve_incident(t0 + 20_000, "i_have_got_it")
    assert _state(sm) == CameraState.ACTIVE


def test_recovery_during_down_suspected_logs_near_miss_and_cancels_alert() -> None:
    sm = CameraStateMachine(_cam_cfg(fall_event_confirm_sec=5.0, recovered_standing_sec=2.0))
    t0 = 200_000
    tr = _track(1)
    sm.step(
        tracks=[tr],
        features_by_track={1: _feat(ts=t0, rapid_fall=True, horizontal=True)},
        zones_by_track={1: _floor_zone()},
        timestamp_ms=t0,
    )
    assert _state(sm) == CameraState.DOWN_SUSPECTED

    # Recovers upright at t+1s and stays standing at t+3.5s -> NEAR_MISS, returns to ACTIVE
    sm.step(
        tracks=[tr],
        features_by_track={1: _feat(ts=t0 + 1000, upright=True)},
        zones_by_track={1: _floor_zone()},
        timestamp_ms=t0 + 1000,
    )
    evs = sm.step(
        tracks=[tr],
        features_by_track={1: _feat(ts=t0 + 3500, upright=True)},
        zones_by_track={1: _floor_zone()},
        timestamp_ms=t0 + 3500,
    )
    assert _state(sm) == CameraState.ACTIVE
    assert any(e.event_type == TelemetryEventType.NEAR_MISS for e in evs)
    assert not any(e.event_type == TelemetryEventType.INCIDENT_TRIGGERED for e in evs)


def test_blind_spot_disappearance_fires_only_when_vanished_mid_room() -> None:
    sm = CameraStateMachine(
        _cam_cfg(blind_spot_disappearance_sec=60.0, active_empty_cooldown_sec=10.0)
    )
    t0 = 300_000
    tr = _track(1)

    # Seen mid-room on floor
    sm.step(
        tracks=[tr],
        features_by_track={1: _feat(ts=t0, upright=True)},
        zones_by_track={1: _floor_zone()},
        timestamp_ms=t0,
    )
    # Disappears mid-room (did NOT cross doorway) -> transitions to WATCH at 10s
    sm.step(tracks=[], features_by_track={}, zones_by_track={}, timestamp_ms=t0 + 11_000)
    assert sm.state == CameraState.WATCH

    # Still vanished at 65s -> emits BLIND_SPOT_DISAPPEARANCE
    evs = sm.step(tracks=[], features_by_track={}, zones_by_track={}, timestamp_ms=t0 + 65_000)
    assert any(e.event_type == TelemetryEventType.BLIND_SPOT_DISAPPEARANCE for e in evs)

    # Contrast: exiting via exit_doorway does NOT fire blind spot
    sm2 = CameraStateMachine(
        _cam_cfg(blind_spot_disappearance_sec=60.0, active_empty_cooldown_sec=10.0)
    )
    sm2.step(
        tracks=[tr],
        features_by_track={1: _feat(ts=t0, upright=True)},
        zones_by_track={1: _floor_zone(doorway=(ZoneType.EXIT_DOORWAY,))},
        timestamp_ms=t0,
    )
    evs2 = sm2.step(tracks=[], features_by_track={}, zones_by_track={}, timestamp_ms=t0 + 70_000)
    assert not any(e.event_type == TelemetryEventType.BLIND_SPOT_DISAPPEARANCE for e in evs2)


def test_vlm_budget_kill_switch_and_false_alarm_rejection() -> None:
    class _FakeVlm:
        def __init__(self, reject: bool) -> None:
            self.calls = 0
            self.reject = reject

        def verify(
            self,
            *,
            home_id: str,
            blurred_jpeg_b64_frames: Sequence[str],
            room_name: str,
            down_tier: str,
        ) -> VlmVerdict | None:
            del home_id, blurred_jpeg_b64_frames, room_name, down_tier
            self.calls += 1
            return VlmVerdict(
                is_person_on_floor_not_furniture=not self.reject,
                posture="furniture" if self.reject else "lying_floor",
                confidence=0.92,
            )

    # Default kill-switch (vlm_enabled=False): zero calls made
    fake_disabled = _FakeVlm(reject=True)
    budget_off = BudgetedVlmVerifier(
        delegate=fake_disabled, vlm_enabled=False, monthly_cap_per_home=1
    )
    assert (
        budget_off.verify(
            home_id="h1", blurred_jpeg_b64_frames=["abc"], room_name="r", down_tier="T1"
        )
        is None
    )
    assert fake_disabled.calls == 0

    # When enabled: VLM rejection cancels DOWN_SUSPECTED and caps monthly calls
    fake_on = _FakeVlm(reject=True)
    budget_on = BudgetedVlmVerifier(delegate=fake_on, vlm_enabled=True, monthly_cap_per_home=1)
    sm = CameraStateMachine(_cam_cfg(fall_event_confirm_sec=2.0), vlm_verifier=budget_on)
    tr = _track(1)
    sm.step(
        tracks=[tr],
        features_by_track={1: _feat(ts=0, rapid_fall=True, horizontal=True)},
        zones_by_track={1: _floor_zone()},
        timestamp_ms=0,
        blurred_frame_b64="ZmFrZQ==",
    )
    evs = sm.step(
        tracks=[tr],
        features_by_track={1: _feat(ts=2500, horizontal=True)},
        zones_by_track={1: _floor_zone()},
        timestamp_ms=2500,
        blurred_frame_b64="ZmFrZQ==",
    )
    assert fake_on.calls == 1
    assert sm.state == CameraState.ACTIVE
    assert any(e.event_type == TelemetryEventType.NEAR_MISS for e in evs)
    # Second call blocked by monthly_cap_per_home=1
    assert (
        budget_on.verify(
            home_id="home_uncle", blurred_jpeg_b64_frames=["abc"], room_name="r", down_tier="T1"
        )
        is None
    )
