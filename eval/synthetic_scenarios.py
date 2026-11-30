"""Deterministic procedural pose/video scenarios & video-only MP4 generator for `make eval`.

Generates realistic ceiling-corner Ring camera scenarios covering:
- Fast falls, Ring 6-8s pre-roll gap long lies, optical-axis falls, slow chair slides,
  occluded beside-bed falls with ByteTrack ID flicker, IR night falls, and WATCH-mode long lies.
- Hard negatives: elevated bed sleep, couch lounging, slow kneel-and-recover, pets (cat/dog),
  caregiver visits with bending, static TV actors, and 140-deg wide-angle edge lean.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import av
import cv2
import numpy as np
from numpy.typing import NDArray

from eval.manifest import ScenarioSpec
from hearthguard_core.config import CameraConfig, HomeConfig
from hearthguard_core.schemas import (
    BoundingBox,
    CameraProvider,
    Keypoint,
    ObjectDetection,
    Point2D,
    Pose17,
    PowerSource,
    ZonePolygon,
    ZoneType,
)
from hearthguard_vision.inference.base import (
    COCO_CAT_ID,
    COCO_DOG_ID,
    COCO_PERSON_ID,
    FrameInferenceResult,
)

FrameScriptFn = Callable[[float], FrameInferenceResult]


@dataclass(frozen=True)
class SyntheticScenario:
    spec: ScenarioSpec
    home_config: HomeConfig
    frame_script: FrameScriptFn


def _make_pose(
    *,
    cx: float,
    foot_y: float,
    height: float,
    torso_angle_deg: float = 0.0,
    foreshortening: float = 1.0,
    squat_factor: float = 1.0,
    conf: float = 0.90,
    occlude_ankles: bool = False,
) -> tuple[BoundingBox, Pose17]:
    """Synthesize a physically consistent normalized 17-keypoint COCO skeleton + bounding box."""
    rad = math.radians(torso_angle_deg)
    # Upright standing proportions
    leg_len = height * 0.48 * squat_factor
    torso_len = height * 0.34 * foreshortening
    head_offset = height * 0.14 * max(0.45, foreshortening)

    ankle_y = min(0.99, max(0.05, foot_y))
    ankle_x = cx

    if abs(torso_angle_deg) >= 50.0:
        # Horizontal/sprawled body lying near floor elevation
        dir_x = 1.0 if torso_angle_deg >= 0 else -1.0
        body_y = min(0.96, max(0.08, foot_y - 0.03))
        hip_x = cx
        hip_y = body_y
        sh_x = cx + dir_x * torso_len * math.sin(abs(rad))
        sh_y = body_y - torso_len * math.cos(abs(rad))
        head_x = sh_x + dir_x * head_offset * math.sin(abs(rad))
        head_y = sh_y - head_offset * math.cos(abs(rad))
        knee_x = hip_x - dir_x * leg_len * 0.45
        knee_y = body_y + 0.01
        ankle_x = hip_x - dir_x * leg_len * 0.90
        ankle_y = body_y + 0.015
    else:
        knee_y = ankle_y - leg_len * 0.5
        hip_y = ankle_y - leg_len
        hip_x = cx
        sh_x = hip_x + torso_len * math.sin(rad)
        sh_y = hip_y - torso_len * math.cos(rad)
        head_x = sh_x + head_offset * math.sin(rad)
        head_y = sh_y - head_offset * math.cos(rad)
        knee_x = cx

    def kp(x: float, y: float, c: float = conf) -> Keypoint:
        return Keypoint(x=min(0.999, max(0.001, x)), y=min(0.999, max(0.001, y)), confidence=c)

    ankle_c = 0.05 if occlude_ankles else conf
    sw = 0.035 if abs(torso_angle_deg) < 50.0 else 0.02
    keypoints = (
        kp(head_x, head_y),  # 0 nose
        kp(head_x - 0.008, head_y - 0.006),  # 1 left_eye
        kp(head_x + 0.008, head_y - 0.006),  # 2 right_eye
        kp(head_x - 0.014, head_y),  # 3 left_ear
        kp(head_x + 0.014, head_y),  # 4 right_ear
        kp(sh_x - sw, sh_y),  # 5 left_shoulder
        kp(sh_x + sw, sh_y),  # 6 right_shoulder
        kp(sh_x - sw * 1.2, (sh_y + hip_y) * 0.5),  # 7 left_elbow
        kp(sh_x + sw * 1.2, (sh_y + hip_y) * 0.5),  # 8 right_elbow
        kp(sh_x - sw * 1.1, hip_y),  # 9 left_wrist
        kp(sh_x + sw * 1.1, hip_y),  # 10 right_wrist
        kp(hip_x - sw * 0.8, hip_y),  # 11 left_hip
        kp(hip_x + sw * 0.8, hip_y),  # 12 right_hip
        kp(knee_x - sw * 0.7, knee_y),  # 13 left_knee
        kp(knee_x + sw * 0.7, knee_y),  # 14 right_knee
        kp(ankle_x - sw * 0.6, ankle_y, ankle_c),  # 15 left_ankle
        kp(ankle_x + sw * 0.6, ankle_y, ankle_c),  # 16 right_ankle
    )
    xs = [k.x for k in keypoints if k.confidence >= 0.2]
    ys = [k.y for k in keypoints if k.confidence >= 0.2]
    pad_x = 0.025
    pad_y = 0.02
    bbox = BoundingBox(
        x1=max(0.0, min(xs) - pad_x),
        y1=max(0.0, min(ys) - pad_y),
        x2=min(1.0, max(xs) + pad_x),
        y2=min(1.0, max(ys) + pad_y),
    )
    return bbox, Pose17(keypoints=keypoints)


def _person_det(bbox: BoundingBox, pose: Pose17, conf: float = 0.90) -> ObjectDetection:
    return ObjectDetection(
        class_id=COCO_PERSON_ID,
        class_name="person",
        confidence=conf,
        bbox=bbox,
        pose=pose,
    )


def _default_living_room_home(camera_id: str = "cam_living") -> HomeConfig:
    couch = ZonePolygon(
        zone_id="z_couch",
        name="Living Room Couch",
        zone_type=ZoneType.COUCH_CHAIR,
        points=[
            Point2D(x=0.05, y=0.45),
            Point2D(x=0.35, y=0.45),
            Point2D(x=0.35, y=0.72),
            Point2D(x=0.05, y=0.72),
        ],
    )
    entry = ZonePolygon(
        zone_id="z_entry",
        name="Front Entry Door",
        zone_type=ZoneType.ENTRY_DOOR,
        points=[
            Point2D(x=0.86, y=0.40),
            Point2D(x=0.99, y=0.40),
            Point2D(x=0.99, y=0.85),
            Point2D(x=0.86, y=0.85),
        ],
    )
    cam = CameraConfig(
        camera_id=camera_id,
        home_id="home_uncle",
        room_name="living_room",
        provider=CameraProvider.REPLAY_FILE,
        power_source=PowerSource.WIRED,
        zones=[couch, entry],
    )
    return HomeConfig(home_id="home_uncle", display_name="Uncle Apartment", cameras=[cam])


def _default_bedroom_home(camera_id: str = "cam_bedroom") -> HomeConfig:
    bed = ZonePolygon(
        zone_id="z_bed",
        name="Main Bed",
        zone_type=ZoneType.BED,
        points=[
            Point2D(x=0.10, y=0.40),
            Point2D(x=0.55, y=0.40),
            Point2D(x=0.55, y=0.72),
            Point2D(x=0.10, y=0.72),
        ],
    )
    cam = CameraConfig(
        camera_id=camera_id,
        home_id="home_uncle",
        room_name="bedroom",
        provider=CameraProvider.REPLAY_FILE,
        power_source=PowerSource.WIRED,
        zones=[bed],
    )
    return HomeConfig(home_id="home_uncle", display_name="Uncle Apartment", cameras=[cam])


def build_standard_scenarios() -> list[SyntheticScenario]:
    """Return the 14 deterministic Phase 0 evaluation scenarios."""
    scenarios: list[SyntheticScenario] = []

    # 1. Fast fall in view on open floor (daylight) -> FALL_EVENT
    def s1_fast_fall(t: float) -> FrameInferenceResult:
        if t < 5.0:
            x = 0.45 + 0.03 * t
            bbox, pose = _make_pose(cx=x, foot_y=0.80, height=0.44, torso_angle_deg=2.0)
        elif t < 6.2:
            prog = (t - 5.0) / 1.2
            bbox, pose = _make_pose(
                cx=0.60,
                foot_y=0.80,
                height=0.44 * (1.0 - 0.55 * prog),
                torso_angle_deg=82.0 * prog,
                squat_factor=1.0 - 0.6 * prog,
            )
        else:
            bbox, pose = _make_pose(cx=0.60, foot_y=0.80, height=0.44, torso_angle_deg=85.0)
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose)], inference_ms=0.3, model_name="synthetic"
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="01_fast_fall_open_floor_day",
                description="Observed 1.2s rapid trip-and-fall onto open living room floor",
                category="fall_in_view",
                expected_incident=True,
                is_in_view_fall=True,
                is_long_lie_60s=True,
                fall_onset_sec=5.0,
                simulated_preroll_lag_sec=0.0,
                duration_sec=75.0,
            ),
            home_config=_default_living_room_home(),
            frame_script=s1_fast_fall,
        )
    )

    # 2. Fast fall with 6s Ring pre-roll gap (stream starts AFTER impact) -> TIER1_OPEN_FLOOR
    def s2_preroll_long_lie(t: float) -> FrameInferenceResult:
        del t
        bbox, pose = _make_pose(cx=0.60, foot_y=0.82, height=0.45, torso_angle_deg=86.0)
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose)], inference_ms=0.3, model_name="synthetic"
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="02_fast_fall_preroll_gap_long_lie",
                description="6s Ring webhook/RTSPS pre-roll gap: live stream opens on motionless open-floor lie",
                category="long_lie_60s",
                expected_incident=True,
                is_in_view_fall=True,
                is_long_lie_60s=True,
                fall_onset_sec=0.0,
                simulated_preroll_lag_sec=6.0,
                duration_sec=90.0,
            ),
            home_config=_default_living_room_home(),
            frame_script=s2_preroll_long_lie,
        )
    )

    # 3. Axial fall straight toward camera (2D torso angle ~ 0 deg, strong foreshortening)
    def s3_axial_fall(t: float) -> FrameInferenceResult:
        if t < 4.0:
            bbox, pose = _make_pose(cx=0.58, foot_y=0.78, height=0.42, torso_angle_deg=1.0)
        else:
            # Lying straight toward lens: 2D angle near 4 deg, torso foreshortened to 0.30, very low compact box
            bbox, pose = _make_pose(
                cx=0.58,
                foot_y=0.80,
                height=0.42,
                torso_angle_deg=4.0,
                foreshortening=0.28,
                squat_factor=0.18,
            )
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose)], inference_ms=0.3, model_name="synthetic"
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="03_axial_fall_toward_camera",
                description="Optical-axis fall toward lens (torso angle ~4 deg, collapsed foreshortening)",
                category="fall_in_view",
                expected_incident=True,
                is_in_view_fall=True,
                is_long_lie_60s=True,
                fall_onset_sec=4.0,
                simulated_preroll_lag_sec=5.0,
                duration_sec=80.0,
            ),
            home_config=_default_living_room_home(),
            frame_script=s3_axial_fall,
        )
    )

    # 4. Slow slide off chair onto open floor (no rapid descent velocity!) + motionless long lie
    def s4_slow_slide(t: float) -> FrameInferenceResult:
        if t < 8.0:
            # Slowly sliding down over 8s onto open floor at x=0.58
            prog = t / 8.0
            bbox, pose = _make_pose(
                cx=0.58,
                foot_y=0.80,
                height=0.44,
                torso_angle_deg=10.0 + 72.0 * prog,
                squat_factor=0.75 - 0.55 * prog,
            )
        else:
            bbox, pose = _make_pose(cx=0.58, foot_y=0.80, height=0.44, torso_angle_deg=84.0)
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose)], inference_ms=0.3, model_name="synthetic"
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="04_slow_slide_long_lie",
                description="Slow 8s collapse onto floor (no rapid velocity spike) followed by motionless lie",
                category="long_lie_60s",
                expected_incident=True,
                is_in_view_fall=True,
                is_long_lie_60s=True,
                fall_onset_sec=6.0,
                simulated_preroll_lag_sec=0.0,
                duration_sec=85.0,
            ),
            home_config=_default_living_room_home(),
            frame_script=s4_slow_slide,
        )
    )

    # 5. Occluded fall on floor BESIDE bed + ByteTrack ID flicker mid-lie -> TIER2_AMBIGUOUS
    def s5_beside_bed_flicker(t: float) -> FrameInferenceResult:
        # Simulate brief 4.5s detection dropout at t=22..26.5s so ByteTrack spawns a fresh track_id!
        if 22.0 <= t < 26.5:
            return FrameInferenceResult(persons=[], inference_ms=0.3, model_name="synthetic")
        # Body rests right at floor level below/beside bed edge (y=0.75, bed bottom=0.72) with occluded ankles
        bbox, pose = _make_pose(
            cx=0.52,
            foot_y=0.77,
            height=0.42,
            torso_angle_deg=80.0,
            conf=0.65,
            occlude_ankles=True,
        )
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose, conf=0.65)], inference_ms=0.3, model_name="synthetic"
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="05_occluded_fall_beside_bed_flicker",
                description="Fall on floor beside bed with occluded ankles and 4.5s track-ID flicker",
                category="long_lie_60s",
                expected_incident=True,
                is_in_view_fall=True,
                is_long_lie_60s=True,
                fall_onset_sec=0.0,
                simulated_preroll_lag_sec=5.0,
                duration_sec=85.0,
                inject_track_id_flicker=True,
            ),
            home_config=_default_bedroom_home(),
            frame_script=s5_beside_bed_flicker,
        )
    )

    # 6. IR Night-mode hallway fall with 7s pre-roll gap + low confidence
    def s6_ir_night(t: float) -> FrameInferenceResult:
        jitter = 0.004 * math.sin(t * 2.0)
        bbox, pose = _make_pose(
            cx=0.62 + jitter,
            foot_y=0.81,
            height=0.43,
            torso_angle_deg=82.0,
            conf=0.58,
        )
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose, conf=0.58)], inference_ms=0.3, model_name="synthetic"
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="06_ir_night_preroll_long_lie",
                description="IR night-mode motionless floor lie after 7s Ring pre-roll lag",
                category="long_lie_60s",
                expected_incident=True,
                is_in_view_fall=True,
                is_long_lie_60s=True,
                fall_onset_sec=0.0,
                simulated_preroll_lag_sec=7.0,
                duration_sec=80.0,
                is_ir_night=True,
            ),
            home_config=_default_living_room_home(),
            frame_script=s6_ir_night,
        )
    )

    # 7. WATCH-mode snapshot polling catches a post-stream motionless long lie
    def s7_watch_long_lie(t: float) -> FrameInferenceResult:
        if t < 10.0:
            bbox, pose = _make_pose(cx=0.60, foot_y=0.79, height=0.43, torso_angle_deg=3.0)
        else:
            bbox, pose = _make_pose(cx=0.60, foot_y=0.80, height=0.43, torso_angle_deg=84.0)
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose)], inference_ms=0.3, model_name="synthetic"
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="07_watch_mode_long_lie",
                description="Stream closes to WATCH mode; 30s snapshot poll detects motionless long lie",
                category="watch_long_lie",
                expected_incident=True,
                is_in_view_fall=False,
                is_long_lie_60s=True,
                fall_onset_sec=10.0,
                simulated_preroll_lag_sec=0.0,
                duration_sec=110.0,
                use_watch_polling=True,
            ),
            home_config=_default_living_room_home(),
            frame_script=s7_watch_long_lie,
        )
    )

    # --- NEGATIVE SCENARIOS (must yield ZERO false alerts) ---

    # 8. Sleeping horizontally ON elevated bed
    def s8_bed_sleep(t: float) -> FrameInferenceResult:
        del t
        bbox, pose = _make_pose(cx=0.30, foot_y=0.58, height=0.35, torso_angle_deg=86.0)
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose)], inference_ms=0.3, model_name="synthetic"
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="08_neg_sleeping_in_bed",
                description="Negative: sleeping horizontally elevated inside bed zone for 120s",
                category="negative_furniture",
                expected_incident=False,
                duration_sec=120.0,
            ),
            home_config=_default_bedroom_home(),
            frame_script=s8_bed_sleep,
        )
    )

    # 9. Lounging / reclining on living room couch
    def s9_couch_lounge(t: float) -> FrameInferenceResult:
        del t
        bbox, pose = _make_pose(cx=0.19, foot_y=0.60, height=0.30, torso_angle_deg=70.0)
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose)], inference_ms=0.3, model_name="synthetic"
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="09_neg_couch_lounging",
                description="Negative: reclining horizontally on couch_chair zone for 120s",
                category="negative_furniture",
                expected_incident=False,
                duration_sec=120.0,
            ),
            home_config=_default_living_room_home(),
            frame_script=s9_couch_lounge,
        )
    )

    # 10. Slow senior kneeling to pick up dropped item (18s) then recovering to standing
    def s10_kneel_recover(t: float) -> FrameInferenceResult:
        if t < 5.0:
            bbox, pose = _make_pose(cx=0.60, foot_y=0.80, height=0.44, torso_angle_deg=2.0)
        elif t < 23.0:
            # Kneeling/crouching (low hip, NOT supine/horizontal -> Tier-2 45s timer, never Tier-1 14s!)
            bbox, pose = _make_pose(
                cx=0.60,
                foot_y=0.80,
                height=0.44,
                torso_angle_deg=25.0,
                squat_factor=0.35,
            )
        elif t < 28.0:
            # Gradually rising back to standing over 5s
            prog = (t - 23.0) / 5.0
            bbox, pose = _make_pose(
                cx=0.60,
                foot_y=0.80,
                height=0.44,
                torso_angle_deg=25.0 * (1.0 - prog),
                squat_factor=0.35 + 0.65 * prog,
            )
        else:
            bbox, pose = _make_pose(cx=0.60, foot_y=0.80, height=0.44, torso_angle_deg=2.0)
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose)], inference_ms=0.3, model_name="synthetic"
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="10_neg_kneel_and_recover",
                description="Negative: senior kneels for 18s to pick up object then stands back up",
                category="negative_adl",
                expected_incident=False,
                duration_sec=60.0,
            ),
            home_config=_default_living_room_home(),
            frame_script=s10_kneel_recover,
        )
    )

    # 11. Pets (cat + dog lying motionless on floor)
    def s11_pets(t: float) -> FrameInferenceResult:
        del t
        cat = ObjectDetection(
            class_id=COCO_CAT_ID,
            class_name="cat",
            confidence=0.88,
            bbox=BoundingBox(x1=0.45, y1=0.72, x2=0.58, y2=0.82),
        )
        dog = ObjectDetection(
            class_id=COCO_DOG_ID,
            class_name="dog",
            confidence=0.91,
            bbox=BoundingBox(x1=0.60, y1=0.70, x2=0.76, y2=0.83),
        )
        return FrameInferenceResult(
            persons=[], pets=[cat, dog], inference_ms=0.3, model_name="synthetic"
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="11_neg_pets_on_floor",
                description="Negative: cat and dog lying motionless on living room floor for 90s",
                category="negative_pet",
                expected_incident=False,
                duration_sec=90.0,
            ),
            home_config=_default_living_room_home(),
            frame_script=s11_pets,
        )
    )

    # 12. Caregiver visit: 2 people, caregiver bends over for 10s then stands up
    def s12_caregiver_visit(t: float) -> FrameInferenceResult:
        # Uncle sitting safely on couch
        u_box, u_pose = _make_pose(cx=0.20, foot_y=0.62, height=0.30, torso_angle_deg=8.0)
        # Caregiver stands, bends for 10s (t=10..20), stands back up
        if 10.0 <= t < 20.0:
            c_box, c_pose = _make_pose(
                cx=0.58, foot_y=0.78, height=0.44, torso_angle_deg=44.0, squat_factor=0.65
            )
        else:
            c_box, c_pose = _make_pose(cx=0.58, foot_y=0.78, height=0.44, torso_angle_deg=3.0)
        return FrameInferenceResult(
            persons=[_person_det(u_box, u_pose), _person_det(c_box, c_pose)],
            inference_ms=0.3,
            model_name="synthetic",
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="12_neg_caregiver_bending",
                description="Negative: caregiver bends down for 10s during visit then resumes standing",
                category="negative_caregiver",
                expected_incident=False,
                duration_sec=60.0,
            ),
            home_config=_default_living_room_home(),
            frame_script=s12_caregiver_visit,
        )
    )

    # 13. TV screen showing a horizontal person lying down for 90s
    def s13_tv_screen(t: float) -> FrameInferenceResult:
        del t
        tv_box = BoundingBox(x1=0.65, y1=0.15, x2=0.92, y2=0.45)
        p_box, p_pose = _make_pose(cx=0.78, foot_y=0.36, height=0.18, torso_angle_deg=86.0)
        return FrameInferenceResult(
            persons=[_person_det(p_box, p_pose, conf=0.80)],
            tv_boxes=[tv_box],
            inference_ms=0.3,
            model_name="synthetic",
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="13_neg_tv_actor_lying_down",
                description="Negative: horizontal actor inside detected COCO tv bounding box for 90s",
                category="negative_tv",
                expected_incident=False,
                duration_sec=90.0,
            ),
            home_config=_default_living_room_home(),
            frame_script=s13_tv_screen,
        )
    )

    # 14. Wide-angle lens edge walking (apparent 26 deg lean at x=0.90)
    def s14_wide_angle_edge(t: float) -> FrameInferenceResult:
        # Walk back and forth across frame with radial lens tilt = 55 * (x - 0.5) degrees
        x = 0.5 + 0.38 * math.sin(t * 0.25)
        lens_tilt = 52.0 * (x - 0.5)
        bbox, pose = _make_pose(cx=x, foot_y=0.80, height=0.43, torso_angle_deg=lens_tilt)
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose)], inference_ms=0.3, model_name="synthetic"
        )

    scenarios.append(
        SyntheticScenario(
            spec=ScenarioSpec(
                scenario_id="14_neg_wide_angle_edge_lean",
                description="Negative: upright walking across 140-deg wide-angle lens edges",
                category="negative_lens_distortion",
                expected_incident=False,
                duration_sec=60.0,
            ),
            home_config=_default_living_room_home(),
            frame_script=s14_wide_angle_edge,
        )
    )

    return scenarios


def write_synthetic_mp4_clip(
    output_path: Path,
    *,
    duration_sec: float = 4.0,
    fps: int = 10,
    width: int = 320,
    height: int = 240,
    is_ir_night: bool = False,
) -> Path:
    """Write a deterministic video-only MP4 test clip via PyAV (zero audio streams)."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = max(1, round(duration_sec * fps))
    with av.open(str(output_path), mode="w") as container:
        stream = container.add_stream("mpeg4", rate=fps)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"

        for idx in range(n_frames):
            img: NDArray[np.uint8] = np.full(
                (height, width, 3), 30 if is_ir_night else 45, dtype=np.uint8
            )
            if not is_ir_night:
                img[:, :, 0] = 60
                img[:, :, 2] = 95
            # Draw moving silhouette
            cx = int(width * (0.25 + 0.5 * (idx / max(1, n_frames - 1))))
            cy = int(height * 0.65)
            color = (200, 200, 200) if is_ir_night else (180, 220, 250)
            cv2.rectangle(img, (cx - 18, cy - 50), (cx + 18, cy + 40), color, -1)
            video_frame = av.VideoFrame.from_ndarray(img, format="bgr24")
            for packet in stream.encode(video_frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return output_path
