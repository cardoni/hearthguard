"""CPU-only passive mobility & stability analyzer built on 17-point COCO pose skeletons.

Zero extra neural-network inference, zero facial recognition, and zero video egress:
- Calibrated walking speed proxy (m/s) using per-camera GroundPlaneCalibrator height scale.
- Cadence proxy (steps/min) estimated from ankle vertical oscillation during walking bouts.
- Sit-to-stand transition counts and chair-rise duration (seconds).
- Furniture-support / leaning instability proxy (sustained torso lean while slow/ambulating
  or reaching toward furniture).
- Active standing/walking seconds vs. sedentary resting seconds.

All metrics are strictly general-wellness activity observations (non-diagnostic).
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Literal

from hearthguard_core.config import CameraConfig
from hearthguard_core.schemas import (
    KP_LEFT_ANKLE,
    KP_LEFT_SHOULDER,
    KP_LEFT_WRIST,
    KP_RIGHT_ANKLE,
    KP_RIGHT_SHOULDER,
    KP_RIGHT_WRIST,
    CameraState,
    Point2D,
    TelemetryEvent,
    TelemetryEventType,
    TrackedPerson,
    ZoneType,
)
from hearthguard_vision.features import PostureFeatures
from hearthguard_vision.geometry import GroundPlaneCalibrator, ZoneAssessment

_TrackPostureState = Literal["unknown", "seated", "rising", "upright", "floor"]


@dataclass
class _TrackMobilityState:
    posture_state: _TrackPostureState = "unknown"
    rise_started_ms: int | None = None
    upright_since_ms: int | None = None
    last_ts_ms: int | None = None
    last_ground: Point2D | None = None
    last_ankle_diff_sign: int = 0
    step_crossings: int = 0
    walk_duration_sec: float = 0.0
    leaning_since_ms: int | None = None
    last_leaning_logged_ms: int = 0
    recent_speeds: deque[float] = field(default_factory=lambda: deque(maxlen=25))


@dataclass
class _WindowAccumulator:
    started_ms: int | None = None
    last_ts_ms: int | None = None
    gait_speeds_m_s: list[float] = field(default_factory=list)
    cadence_samples_spm: list[float] = field(default_factory=list)
    sit_to_stand_durations_sec: list[float] = field(default_factory=list)
    support_leaning_count: int = 0
    active_seconds: float = 0.0
    sedentary_seconds: float = 0.0

    def has_data(self) -> bool:
        return bool(
            self.gait_speeds_m_s
            or self.sit_to_stand_durations_sec
            or self.support_leaning_count > 0
            or self.active_seconds >= 2.0
            or self.sedentary_seconds >= 2.0
        )


class PassiveMobilityAnalyzer:
    """Computes calibrated gait, sit-to-stand, and stability metrics per camera on CPU."""

    def __init__(
        self,
        config: CameraConfig,
        calibrator: GroundPlaneCalibrator,
        *,
        emit_interval_sec: float = 30.0,
    ) -> None:
        self._cfg = config
        self._t = config.thresholds
        self._calibrator = calibrator
        self._emit_interval_ms = round(emit_interval_sec * 1000)
        self._tracks: dict[int, _TrackMobilityState] = {}
        self._acc = _WindowAccumulator()

    def step(
        self,
        *,
        tracks: list[TrackedPerson],
        features_by_track: dict[int, PostureFeatures],
        zones_by_track: dict[int, ZoneAssessment],
        camera_state: CameraState,
        timestamp_ms: int,
    ) -> list[TelemetryEvent]:
        """Observe one processed frame and emit MOBILITY_SNAPSHOT when a window matures."""
        if not self._t.mobility_tracking_enabled:
            return []

        active_ids = {t.track_id for t in tracks}
        for tid in list(self._tracks):
            if tid not in active_ids:
                last_t = self._tracks[tid].last_ts_ms
                if last_t is not None and (timestamp_ms - last_t) > 15_000:
                    del self._tracks[tid]

        if not tracks:
            if (
                self._acc.started_ms is not None
                and self._acc.last_ts_ms is not None
                and (timestamp_ms - self._acc.last_ts_ms) >= 8_000
                and self._acc.has_data()
            ):
                ev = self._flush_event(camera_state=camera_state, timestamp_ms=timestamp_ms)
                return [ev] if ev is not None else []
            return []

        if self._acc.started_ms is None:
            self._acc.started_ms = timestamp_ms
        self._acc.last_ts_ms = timestamp_ms

        ref_h_m = self._t.mobility_reference_height_m
        min_kp = self._t.min_keypoint_confidence

        for tr in tracks:
            feat = features_by_track.get(tr.track_id)
            zone = zones_by_track.get(tr.track_id)
            if feat is None or zone is None:
                continue

            st = self._tracks.setdefault(tr.track_id, _TrackMobilityState())
            dt_sec = 0.0
            if st.last_ts_ms is not None:
                dt_sec = max(0.0, (timestamp_ms - st.last_ts_ms) / 1000.0)
                if dt_sec > 3.0:
                    # Reset temporal velocity state across long tracking gaps
                    dt_sec = 0.0
                    st.last_ground = None
                    st.leaning_since_ms = None

            # 1. Active vs. Sedentary time accumulation
            if dt_sec > 0.0:
                if feat.is_clearly_upright:
                    self._acc.active_seconds += dt_sec
                elif feat.is_low_or_seated and not feat.is_horizontal_collapsed:
                    self._acc.sedentary_seconds += dt_sec

            # 2. Sit-to-Stand transition tracking (seated/furniture -> rising -> clearly upright)
            is_seated_posture = (
                feat.is_low_or_seated
                and not feat.is_horizontal_collapsed
                and zone.primary_zone
                in (ZoneType.COUCH_CHAIR, ZoneType.SEATING, ZoneType.BED, ZoneType.FLOOR)
            )
            if feat.is_horizontal_collapsed and zone.primary_zone == ZoneType.FLOOR:
                st.posture_state = "floor"
                st.rise_started_ms = None
                st.upright_since_ms = None
            elif is_seated_posture:
                st.posture_state = "seated"
                st.rise_started_ms = None
                st.upright_since_ms = None
            elif st.posture_state == "seated" and (
                feat.is_actively_recovering or feat.is_clearly_upright
            ):
                st.posture_state = "rising"
                st.rise_started_ms = timestamp_ms
                st.upright_since_ms = timestamp_ms if feat.is_clearly_upright else None
            elif st.posture_state == "rising":
                if feat.is_clearly_upright:
                    if st.upright_since_ms is None:
                        st.upright_since_ms = timestamp_ms
                    # Confirm sustained standing (>= 0.4s) to complete chair-rise transition
                    if (
                        timestamp_ms - st.upright_since_ms
                    ) >= 400 and st.rise_started_ms is not None:
                        rise_sec = (st.upright_since_ms - st.rise_started_ms) / 1000.0
                        if 0.3 <= rise_sec <= 15.0:
                            self._acc.sit_to_stand_durations_sec.append(round(rise_sec, 2))
                        st.posture_state = "upright"
                        st.rise_started_ms = None
                elif (
                    st.rise_started_ms is not None and (timestamp_ms - st.rise_started_ms) > 15_000
                ):
                    st.posture_state = "unknown"
                    st.rise_started_ms = None
            elif feat.is_clearly_upright:
                st.posture_state = "upright"

            # 3. Calibrated Walking Speed & Cadence Proxy (when upright on open floor)
            speed_m_s = 0.0
            if feat.is_clearly_upright and st.last_ground is not None and 0.08 <= dt_sec <= 2.0:
                expected_h = self._calibrator.expected_standing_height(zone.ground_contact)
                meters_per_unit = ref_h_m / max(expected_h, 0.12)
                # Perspective depth correction: vertical ground motion covers more ground than horizontal
                dx_m = (zone.ground_contact.x - st.last_ground.x) * meters_per_unit
                dy_m = (zone.ground_contact.y - st.last_ground.y) * meters_per_unit * 1.35
                dist_m = math.hypot(dx_m, dy_m)
                speed_m_s = dist_m / dt_sec

                if 0.15 <= speed_m_s <= 2.4:
                    st.recent_speeds.append(speed_m_s)
                    self._acc.gait_speeds_m_s.append(speed_m_s)
                    st.walk_duration_sec += dt_sec

                    # Cadence proxy from alternating left/right ankle y-crossings
                    if tr.pose is not None:
                        la = tr.pose.keypoints[KP_LEFT_ANKLE]
                        ra = tr.pose.keypoints[KP_RIGHT_ANKLE]
                        if la.confidence >= min_kp and ra.confidence >= min_kp:
                            diff = la.y - ra.y
                            if abs(diff) >= 0.008:
                                sign = 1 if diff > 0 else -1
                                if st.last_ankle_diff_sign != 0 and sign != st.last_ankle_diff_sign:
                                    st.step_crossings += 1
                                st.last_ankle_diff_sign = sign
                    if st.walk_duration_sec >= 2.0 and st.step_crossings >= 2:
                        cadence = (st.step_crossings / st.walk_duration_sec) * 60.0
                        if 40.0 <= cadence <= 160.0:
                            self._acc.cadence_samples_spm.append(cadence)
                        st.step_crossings = 0
                        st.walk_duration_sec = 0.0

            # 4. Furniture-Support / Leaning Instability Proxy
            # Sustained cautious torso lean (18-48 deg) while upright/slow or reaching sideways
            arm_reaching_out = False
            if tr.pose is not None:
                ls = tr.pose.keypoints[KP_LEFT_SHOULDER]
                rs = tr.pose.keypoints[KP_RIGHT_SHOULDER]
                lw = tr.pose.keypoints[KP_LEFT_WRIST]
                rw = tr.pose.keypoints[KP_RIGHT_WRIST]
                if ls.confidence >= min_kp and rs.confidence >= min_kp:
                    sh_span = max(abs(ls.x - rs.x), 0.04)
                    sh_cx = (ls.x + rs.x) * 0.5
                    if lw.confidence >= min_kp and abs(lw.x - sh_cx) > sh_span * 1.15:
                        arm_reaching_out = True
                    if rw.confidence >= min_kp and abs(rw.x - sh_cx) > sh_span * 1.15:
                        arm_reaching_out = True

            is_cautious_lean = (
                not feat.is_horizontal_collapsed
                and 18.0 <= feat.torso_angle_deg < 48.0
                and feat.height_ratio >= 0.55
                and (speed_m_s < 0.45 or arm_reaching_out)
            )
            if is_cautious_lean:
                if st.leaning_since_ms is None:
                    st.leaning_since_ms = timestamp_ms
                elif (timestamp_ms - st.leaning_since_ms) >= 2_000 and (
                    timestamp_ms - st.last_leaning_logged_ms
                ) >= 30_000:
                    self._acc.support_leaning_count += 1
                    st.last_leaning_logged_ms = timestamp_ms
                    st.leaning_since_ms = None
            else:
                st.leaning_since_ms = None

            st.last_ts_ms = timestamp_ms
            st.last_ground = zone.ground_contact

        if (
            self._acc.started_ms is not None
            and (timestamp_ms - self._acc.started_ms) >= self._emit_interval_ms
            and self._acc.has_data()
        ):
            ev = self._flush_event(camera_state=camera_state, timestamp_ms=timestamp_ms)
            return [ev] if ev is not None else []
        return []

    def flush(self, *, camera_state: CameraState, timestamp_ms: int) -> TelemetryEvent | None:
        """Force-emit accumulated mobility metrics at the end of a session or replay."""
        if not self._t.mobility_tracking_enabled or not self._acc.has_data():
            return None
        return self._flush_event(camera_state=camera_state, timestamp_ms=timestamp_ms)

    def _flush_event(
        self,
        *,
        camera_state: CameraState,
        timestamp_ms: int,
    ) -> TelemetryEvent | None:
        acc = self._acc
        self._acc = _WindowAccumulator()
        if not acc.has_data():
            return None

        avg_gait = (
            round(sum(acc.gait_speeds_m_s) / len(acc.gait_speeds_m_s), 3)
            if acc.gait_speeds_m_s
            else None
        )
        avg_cadence = (
            round(sum(acc.cadence_samples_spm) / len(acc.cadence_samples_spm), 1)
            if acc.cadence_samples_spm
            else None
        )
        avg_sts = (
            round(
                sum(acc.sit_to_stand_durations_sec) / len(acc.sit_to_stand_durations_sec),
                2,
            )
            if acc.sit_to_stand_durations_sec
            else None
        )
        details: dict[str, object] = {
            "gait_speed_m_s": avg_gait,
            "gait_samples": len(acc.gait_speeds_m_s),
            "cadence_spm": avg_cadence,
            "sit_to_stand_count": len(acc.sit_to_stand_durations_sec),
            "sit_to_stand_avg_sec": avg_sts,
            "support_leaning_count": acc.support_leaning_count,
            "active_seconds": round(acc.active_seconds, 1),
            "sedentary_seconds": round(acc.sedentary_seconds, 1),
            "ground_plane_calibrated": self._calibrator.is_calibrated,
        }
        return TelemetryEvent(
            org_id=self._cfg.org_id,
            home_id=self._cfg.home_id,
            camera_id=self._cfg.camera_id,
            room_name=self._cfg.room_name,
            timestamp_ms=timestamp_ms,
            event_type=TelemetryEventType.MOBILITY_SNAPSHOT,
            camera_state=camera_state,
            active_person_count=len(self._tracks),
            details=details,
        )
