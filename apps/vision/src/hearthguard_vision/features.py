"""Pose, foreshortening, velocity, and upward-recovery feature extraction.

Handles:
- Wide-angle lens-tilt corrected 2D torso angle.
- Optical-axis fall detection via torso foreshortening + height compactness (catches falls
  straight toward/away from the lens where 2D torso angle stays ~0 degrees).
- Sliding-window vertical descent velocity and drop ratio (FALL_EVENT).
- Upward recovery progress tracking to avoid false alarms on slow seniors getting up.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

from hearthguard_core.config import DetectionThresholds
from hearthguard_core.schemas import TrackedPerson
from hearthguard_vision.geometry import GroundPlaneCalibrator, ZoneAssessment


@dataclass(frozen=True)
class _HistoryPoint:
    timestamp_ms: int
    hip_y: float
    shoulder_y: float
    bbox_height: float
    torso_len: float | None


@dataclass(frozen=True)
class PostureFeatures:
    """Rich geometric & temporal posture features for one tracked person at one frame."""

    track_id: int
    timestamp_ms: int
    torso_angle_deg: float
    signed_raw_torso_angle_deg: float
    torso_foreshortening_ratio: float
    height_ratio: float
    hip_height_ratio: float
    bbox_aspect_ratio: float
    descent_vel_norm_per_sec: float
    recent_drop_ratio: float
    upward_recovery_vel_per_sec: float
    pose_confidence: float
    is_horizontal_collapsed: bool
    is_low_or_seated: bool
    is_clearly_upright: bool
    is_rapid_fall_event: bool
    is_actively_recovering: bool


class PostureFeatureExtractor:
    """Stateful sliding-window feature extractor for tracked persons."""

    _RAPID_DESCENT_IMPACT_WINDOW_MS = 1_400

    def __init__(
        self,
        calibrator: GroundPlaneCalibrator,
        thresholds: DetectionThresholds,
    ) -> None:
        self._calibrator = calibrator
        self._t = thresholds
        self._history: dict[int, deque[_HistoryPoint]] = {}
        self._standing_torso_by_track: dict[int, float] = {}
        self._last_rapid_descent_ms: dict[int, int] = {}

    def extract(
        self,
        track: TrackedPerson,
        zone: ZoneAssessment,
        timestamp_ms: int,
    ) -> PostureFeatures:
        ground = zone.ground_contact
        expected_h = self._calibrator.expected_standing_height(ground)
        expected_torso = self._standing_torso_by_track.get(
            track.track_id,
            self._calibrator.expected_standing_torso_len(ground),
        )
        local_vert_deg = self._calibrator.local_vertical_tilt_deg(ground)

        min_kp = self._t.min_keypoint_confidence
        shoulder_res = track.pose.shoulder_midpoint(min_kp) if track.pose is not None else None
        hip_res = track.pose.hip_midpoint(min_kp) if track.pose is not None else None

        signed_raw_angle = 0.0
        torso_len: float | None = None
        pose_conf = track.confidence * 0.6

        if shoulder_res is not None and hip_res is not None:
            sh_pt, sh_conf = shoulder_res
            hip_pt, hip_conf = hip_res
            dx = sh_pt.x - hip_pt.x
            # Image y grows downward; upright shoulder has smaller y than hip -> dy_up > 0
            dy_up = hip_pt.y - sh_pt.y
            torso_len = math.hypot(dx, dy_up)
            signed_raw_angle = math.degrees(math.atan2(dx, max(dy_up, 1e-6)))
            if dy_up < 0:
                # Inverted/head-below-hips posture: definitely >= 90 deg from upright
                signed_raw_angle = math.copysign(
                    90.0 + abs(math.degrees(math.atan2(dx, -dy_up))), dx
                )
            pose_conf = min(1.0, (sh_conf + hip_conf) * 0.5)
            hip_y = hip_pt.y
            shoulder_y = sh_pt.y
        else:
            # Graceful degradation under partial occlusion: infer proxy angle from bbox aspect
            hip_y = track.bbox.y1 + track.bbox.height * 0.55
            shoulder_y = track.bbox.y1 + track.bbox.height * 0.20
            if track.bbox.aspect_ratio >= self._t.bbox_horizontal_aspect_ratio:
                signed_raw_angle = 75.0
            elif track.bbox.height / max(expected_h, 1e-4) <= self._t.compact_height_ratio:
                signed_raw_angle = 55.0

        # Lens-tilt corrected torso angle from local vertical
        torso_angle_deg = abs(signed_raw_angle - local_vert_deg)
        height_ratio = track.bbox.height / max(expected_h, 1e-4)
        hip_height_ratio = max(0.0, ground.y - hip_y) / max(expected_h, 1e-4)
        leg_fraction = max(0.0, ground.y - hip_y) / max(track.bbox.height, 1e-4)
        foreshortening_ratio = (
            (torso_len / max(expected_torso, 1e-4)) if torso_len is not None else height_ratio
        )

        # Update per-track standing reference & online ground-plane calibration when clearly upright.
        # On uncalibrated ceiling/distant mounts, allow a scale-invariant standing bootstrap so
        # GroundPlaneCalibrator converges instead of staying stuck on wall-mount priors.
        is_cold_start_standing = (
            not self._calibrator.is_calibrated
            and not zone.on_elevated_furniture
            and torso_angle_deg < 24.0
            and track.bbox.aspect_ratio < 0.72
            and track.bbox.height >= 0.16
            and leg_fraction >= 0.34
        )
        is_clearly_upright = (
            torso_angle_deg < 30.0
            and height_ratio >= 0.72
            and track.bbox.aspect_ratio <= 0.92
            and hip_height_ratio >= 0.42
        ) or is_cold_start_standing
        if is_clearly_upright and track.confidence >= 0.50:
            if torso_len is not None and torso_len > 0.02:
                prev = self._standing_torso_by_track.get(track.track_id)
                self._standing_torso_by_track[track.track_id] = (
                    torso_len if prev is None else (0.8 * prev + 0.2 * torso_len)
                )
            self._calibrator.observe_standing(
                foot_point=ground,
                bbox_height=track.bbox.height,
                torso_len=torso_len,
                signed_torso_angle_deg=signed_raw_angle,
            )

        # Update sliding window history
        hist = self._history.setdefault(track.track_id, deque(maxlen=40))
        hist.append(
            _HistoryPoint(
                timestamp_ms=timestamp_ms,
                hip_y=hip_y,
                shoulder_y=shoulder_y,
                bbox_height=track.bbox.height,
                torso_len=torso_len,
            )
        )
        window_ms = round(self._t.rapid_descent_window_sec * 1000)
        while len(hist) > 2 and (timestamp_ms - hist[0].timestamp_ms) > max(window_ms, 2500):
            hist.popleft()

        # Compute peak descent velocity & drop over rapid_descent_window_sec
        descent_vel_norm = 0.0
        recent_drop_ratio = 0.0
        for pt in hist:
            dt_sec = (timestamp_ms - pt.timestamp_ms) / 1000.0
            if 0.15 <= dt_sec <= self._t.rapid_descent_window_sec:
                # Positive delta_y means moving downward in image coordinates
                dy_hip = (hip_y - pt.hip_y) / max(expected_h, 1e-4)
                dy_sh = (shoulder_y - pt.shoulder_y) / max(expected_h, 1e-4)
                drop = max(dy_hip, dy_sh * 0.85)
                recent_drop_ratio = max(recent_drop_ratio, drop)
                descent_vel_norm = max(descent_vel_norm, drop / dt_sec)

        # Compute upward recovery progress over recent 0.6s .. 2.0s window (negative delta_y = rising)
        upward_vel = 0.0
        for pt in hist:
            dt_sec = (timestamp_ms - pt.timestamp_ms) / 1000.0
            if 0.6 <= dt_sec <= 2.2:
                rise_sh = (pt.shoulder_y - shoulder_y) / max(expected_h, 1e-4)
                rise_h = (track.bbox.height - pt.bbox_height) / max(expected_h, 1e-4)
                upward_vel = max(upward_vel, max(rise_sh, rise_h) / dt_sec)

        # Axial/foreshortened fall OR classic horizontal sprawl
        has_reliable_torso_pose = (
            shoulder_res is not None and hip_res is not None and pose_conf >= 0.40
        )
        # Standing person bending forward at the waist still has full leg elevation & tall narrow box.
        is_standing_bend = (
            height_ratio >= 0.72
            and hip_height_ratio >= 0.48
            and leg_fraction >= 0.42
            and track.bbox.aspect_ratio < 0.68
        )
        # Wide bbox (e.g. outstretched arms while sitting) must not override a clearly vertical torso.
        pose_contradicts_horizontal = (
            has_reliable_torso_pose and torso_angle_deg < 35.0 and foreshortening_ratio > 0.65
        )

        is_axial_collapse = (
            foreshortening_ratio <= self._t.foreshortening_collapsed_ratio
            and height_ratio <= self._t.compact_height_ratio
            and hip_height_ratio <= self._t.low_hip_height_ratio
        )
        is_horizontal_collapsed = (
            (torso_angle_deg >= self._t.torso_horizontal_deg and not is_standing_bend)
            or (
                track.bbox.aspect_ratio >= self._t.bbox_horizontal_aspect_ratio
                and not pose_contradicts_horizontal
            )
            or is_axial_collapse
        )
        is_low_or_seated = (
            is_horizontal_collapsed
            or height_ratio <= self._t.compact_height_ratio + 0.08
            or hip_height_ratio <= self._t.low_hip_height_ratio
            or (torso_angle_deg >= self._t.torso_horizontal_deg - 12.0 and not is_standing_bend)
        )
        is_actively_recovering = (
            upward_vel >= self._t.upward_recovery_vel_threshold and not is_clearly_upright
        )

        # Bridge mid-fall peak descent into landing collapse: downward velocity peaks just before
        # floor impact decelerates the body into horizontal sprawl.
        if zone.on_elevated_furniture or is_clearly_upright:
            self._last_rapid_descent_ms.pop(track.track_id, None)
        elif (
            descent_vel_norm >= self._t.rapid_descent_vel_per_sec
            and recent_drop_ratio >= self._t.rapid_descent_min_drop_ratio
        ):
            self._last_rapid_descent_ms[track.track_id] = timestamp_ms

        last_rapid = self._last_rapid_descent_ms.get(track.track_id)
        had_recent_rapid_descent = (
            last_rapid is not None
            and (timestamp_ms - last_rapid) <= self._RAPID_DESCENT_IMPACT_WINDOW_MS
        )
        is_rapid_fall_event = (
            not zone.on_elevated_furniture and is_horizontal_collapsed and had_recent_rapid_descent
        )

        return PostureFeatures(
            track_id=track.track_id,
            timestamp_ms=timestamp_ms,
            torso_angle_deg=torso_angle_deg,
            signed_raw_torso_angle_deg=signed_raw_angle,
            torso_foreshortening_ratio=foreshortening_ratio,
            height_ratio=height_ratio,
            hip_height_ratio=hip_height_ratio,
            bbox_aspect_ratio=track.bbox.aspect_ratio,
            descent_vel_norm_per_sec=descent_vel_norm,
            recent_drop_ratio=recent_drop_ratio,
            upward_recovery_vel_per_sec=upward_vel,
            pose_confidence=pose_conf,
            is_horizontal_collapsed=is_horizontal_collapsed,
            is_low_or_seated=is_low_or_seated,
            is_clearly_upright=is_clearly_upright,
            is_rapid_fall_event=is_rapid_fall_event,
            is_actively_recovering=is_actively_recovering,
        )

    def prune_stale(self, active_track_ids: set[int], now_ms: int) -> None:
        for tid in list(self._history):
            if tid not in active_track_ids:
                hist = self._history[tid]
                if not hist or (now_ms - hist[-1].timestamp_ms) > 30_000:
                    del self._history[tid]
                    self._standing_torso_by_track.pop(tid, None)
                    self._last_rapid_descent_ms.pop(tid, None)
