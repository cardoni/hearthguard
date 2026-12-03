"""Multi-vantage Scenario Matrix & structured-prompt synthetic gap generator (Task 5).

Covers every target scenario in HearthGuard's deployment matrix across three camera
vantage points (`high_corner_wide` Ring mount, `eye_level_wall`, `ceiling_top`) —
explicitly targeting taxonomy gaps missing from staged OmniFall splits:
- Tripping, stumbling, falling forward / backward / sideways
- Sleeping on a couch, rolling off a couch, sitting down hard, lying down deliberately
- Getting up after a fall, crawling, being helped up by another person
- Elderly-appearing slower mechanics, 4 room types (living_room, bedroom, kitchen, hallway),
  3 lighting modes (daylight, dim_evening, ir_night), and occluded vs. open-floor views

Every scenario records its structured prompt template, rendered prompt (following the
OF-Syn structured-prompt convention), generator version, and deterministic seed so
both procedural pose playback and external video synthesis are 100% reproducible.
"""

from __future__ import annotations

import json
import math
import statistics
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import numpy as np
from numpy.typing import NDArray

from eval.omnifall import (
    ClipEvalResult,
    SplitEvalMetrics,
    aggregate_split_metrics,
)
from eval.synthetic_scenarios import FrameScriptFn, _make_pose, _person_det
from hearthguard_core.clock import SimulatedClock
from hearthguard_core.config import CameraConfig, DetectionThresholds, HomeConfig
from hearthguard_core.schemas import (
    CameraProvider,
    CameraState,
    DownTier,
    FrameMetadata,
    Point2D,
    PowerSource,
    TelemetryEvent,
    TelemetryEventType,
    ZonePolygon,
    ZoneType,
)
from hearthguard_ring_client.source import VideoFrame
from hearthguard_vision.inference.base import FrameInferenceResult
from hearthguard_vision.pipeline import VisionPipeline

CameraVantage = Literal["high_corner_wide", "eye_level_wall", "ceiling_top"]
RoomType = Literal["living_room", "bedroom", "kitchen", "hallway"]
LightingMode = Literal["daylight", "dim_evening", "ir_night"]

GENERATOR_ID = "hearthguard_procedural_pose_matrix_v1"

PROMPT_TEMPLATE = (
    "Static {camera_desc} camera in a {room_desc} under {lighting_desc} lighting. "
    "An {age_desc} resident performs: {action_desc}. "
    "No camera movement, realistic home geometry, single-view video-only capture."
)

_CAMERA_DESC: dict[CameraVantage, str] = {
    "high_corner_wide": "high-corner 140-deg wide-angle wall/ceiling mount (Ring-style)",
    "eye_level_wall": "eye-level wall-mounted indoor security",
    "ceiling_top": "overhead ceiling-mounted top-down",
}

_LIGHTING_DESC: dict[LightingMode, str] = {
    "daylight": "bright natural daytime",
    "dim_evening": "warm dim evening lamp",
    "ir_night": "monochrome 850nm infrared night-vision",
}


@dataclass(frozen=True)
class SyntheticPromptRecord:
    """Reproducible structured-prompt provenance record for one synthetic gap scenario."""

    scenario_id: str
    scenario_family: str
    generator: str
    prompt_template: str
    rendered_prompt: str
    seed: int
    camera_vantage: CameraVantage
    room_type: RoomType
    lighting: LightingMode
    age_group: str
    fall_direction: str
    occlusion: str
    omnifall_gap_reason: str
    gt_has_fall: bool
    gt_has_fallen: bool
    expected_incident: bool
    fall_onset_sec: float | None
    fallen_start_sec: float | None
    fallen_end_sec: float | None
    duration_sec: float


@dataclass(frozen=True)
class MatrixScenario:
    prompt: SyntheticPromptRecord
    home_config: HomeConfig
    frame_script: FrameScriptFn


class _MatrixScriptEngine:
    def __init__(self, script: FrameScriptFn, start_ms: int) -> None:
        self._script = script
        self._start_ms = start_ms

    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        del frame_bgr
        t_sec = max(0.0, (timestamp_ms - self._start_ms) / 1000.0)
        return self._script(t_sec)


def _vantage_params(vantage: CameraVantage) -> tuple[float, float, float, float]:
    """Return (standing_height, floor_y, upright_foreshortening, edge_lens_tilt_deg)."""
    if vantage == "high_corner_wide":
        return (0.42, 0.80, 0.96, 14.0)
    if vantage == "eye_level_wall":
        return (0.52, 0.88, 1.00, 2.0)
    # ceiling_top: stronger foreshortening and more compact upright height
    return (0.31, 0.72, 0.62, 6.0)


def _lighting_conf(lighting: LightingMode) -> float:
    if lighting == "daylight":
        return 0.90
    if lighting == "dim_evening":
        return 0.74
    return 0.60


def _build_room_home(
    camera_id: str,
    room: RoomType,
    vantage: CameraVantage,
    thresholds: DetectionThresholds | None = None,
) -> HomeConfig:
    zones: list[ZonePolygon] = []
    if room == "living_room":
        y_top, y_bot = (0.44, 0.71) if vantage != "ceiling_top" else (0.35, 0.62)
        zones.append(
            ZonePolygon(
                zone_id="z_couch",
                name="Living Room Couch",
                zone_type=ZoneType.COUCH_CHAIR,
                points=[
                    Point2D(x=0.06, y=y_top),
                    Point2D(x=0.38, y=y_top),
                    Point2D(x=0.38, y=y_bot),
                    Point2D(x=0.06, y=y_bot),
                ],
            )
        )
    elif room == "bedroom":
        y_top, y_bot = (0.40, 0.70) if vantage != "ceiling_top" else (0.32, 0.60)
        zones.append(
            ZonePolygon(
                zone_id="z_bed",
                name="Bedroom Bed",
                zone_type=ZoneType.BED,
                points=[
                    Point2D(x=0.08, y=y_top),
                    Point2D(x=0.52, y=y_top),
                    Point2D(x=0.52, y=y_bot),
                    Point2D(x=0.08, y=y_bot),
                ],
            )
        )
    elif room == "hallway":
        zones.append(
            ZonePolygon(
                zone_id="z_entry",
                name="Hallway Door",
                zone_type=ZoneType.ENTRY_DOOR,
                points=[
                    Point2D(x=0.87, y=0.38),
                    Point2D(x=0.99, y=0.38),
                    Point2D(x=0.99, y=0.86),
                    Point2D(x=0.87, y=0.86),
                ],
            )
        )

    th = thresholds or DetectionThresholds()
    cam = CameraConfig(
        camera_id=camera_id,
        home_id="home_matrix",
        room_name=room,
        provider=CameraProvider.REPLAY_FILE,
        power_source=PowerSource.WIRED,
        zones=zones,
        thresholds=th,
    )
    return HomeConfig(
        home_id="home_matrix",
        display_name="Scenario Matrix Home",
        cameras=[cam],
        thresholds=th,
    )


def _make_prompt(
    *,
    scenario_id: str,
    scenario_family: str,
    seed: int,
    vantage: CameraVantage,
    room: RoomType,
    lighting: LightingMode,
    age_group: str,
    fall_direction: str,
    occlusion: str,
    action_desc: str,
    gap_reason: str,
    gt_has_fall: bool,
    gt_has_fallen: bool,
    expected_incident: bool,
    fall_onset_sec: float | None,
    fallen_start_sec: float | None,
    fallen_end_sec: float | None,
    duration_sec: float,
) -> SyntheticPromptRecord:
    age_desc = (
        "elderly adult (75+ years old)"
        if age_group == "elderly_65_plus"
        else "older adult (60-70 years old)"
    )
    rendered = PROMPT_TEMPLATE.format(
        camera_desc=_CAMERA_DESC[vantage],
        room_desc=room.replace("_", " "),
        lighting_desc=_LIGHTING_DESC[lighting],
        age_desc=age_desc,
        action_desc=action_desc,
    )
    return SyntheticPromptRecord(
        scenario_id=scenario_id,
        scenario_family=scenario_family,
        generator=GENERATOR_ID,
        prompt_template=PROMPT_TEMPLATE,
        rendered_prompt=rendered,
        seed=seed,
        camera_vantage=vantage,
        room_type=room,
        lighting=lighting,
        age_group=age_group,
        fall_direction=fall_direction,
        occlusion=occlusion,
        omnifall_gap_reason=gap_reason,
        gt_has_fall=gt_has_fall,
        gt_has_fallen=gt_has_fallen,
        expected_incident=expected_incident,
        fall_onset_sec=fall_onset_sec,
        fallen_start_sec=fallen_start_sec,
        fallen_end_sec=fallen_end_sec,
        duration_sec=duration_sec,
    )


def build_scenario_matrix(
    thresholds: DetectionThresholds | None = None,
) -> list[MatrixScenario]:
    """Build the 36-scenario multi-vantage matrix (12 target families x 3 camera angles)."""
    vantages: tuple[CameraVantage, ...] = ("high_corner_wide", "eye_level_wall", "ceiling_top")
    scenarios: list[MatrixScenario] = []
    seed_counter = 1000

    for v_idx, vantage in enumerate(vantages):
        stand_h, floor_y, up_fore, tilt = _vantage_params(vantage)
        lighting_cycle: tuple[LightingMode, ...] = ("daylight", "dim_evening", "ir_night")

        # ------------------------------------------------------------------
        # 1. Tripping forward in hallway -> fall + sustained fallen
        # ------------------------------------------------------------------
        seed_counter += 1
        light1: LightingMode = lighting_cycle[v_idx]
        c1 = _lighting_conf(light1)

        def _trip_forward(
            t: float,
            _h: float = stand_h,
            _fy: float = floor_y,
            _uf: float = up_fore,
            _c: float = c1,
            _v: CameraVantage = vantage,
        ) -> FrameInferenceResult:
            if t < 4.0:
                x = 0.42 + 0.04 * t
                box, pose = _make_pose(
                    cx=x, foot_y=_fy, height=_h, torso_angle_deg=4.0, foreshortening=_uf, conf=_c
                )
            elif t < 5.1:
                p = (t - 4.0) / 1.1
                fore = _uf * (1.0 - 0.65 * p) if _v == "ceiling_top" else _uf * (1.0 - 0.15 * p)
                ang = 12.0 + 70.0 * p if _v != "ceiling_top" else 8.0 + 38.0 * p
                box, pose = _make_pose(
                    cx=0.58 + 0.04 * p,
                    foot_y=_fy,
                    height=_h * (1.0 - 0.48 * p),
                    torso_angle_deg=ang,
                    foreshortening=fore,
                    squat_factor=1.0 - 0.70 * p,
                    conf=_c,
                )
            else:
                if _v == "ceiling_top":
                    box, pose = _make_pose(
                        cx=0.62,
                        foot_y=_fy,
                        height=_h,
                        torso_angle_deg=72.0,
                        foreshortening=0.35,
                        squat_factor=0.25,
                        conf=_c,
                    )
                else:
                    box, pose = _make_pose(
                        cx=0.62, foot_y=_fy, height=_h, torso_angle_deg=84.0, conf=_c
                    )
            return FrameInferenceResult(
                persons=[_person_det(box, pose, conf=_c)], inference_ms=0.3, model_name="matrix"
            )

        scenarios.append(
            MatrixScenario(
                prompt=_make_prompt(
                    scenario_id=f"mx_01_trip_forward_{vantage}",
                    scenario_family="trip_forward",
                    seed=seed_counter,
                    vantage=vantage,
                    room="hallway",
                    lighting=light1,
                    age_group="elderly_65_plus",
                    fall_direction="forward",
                    occlusion="open_floor",
                    action_desc="walking down hallway, tripping on rug edge, falling forward and remaining motionless on floor",
                    gap_reason="Elderly hallway trip under varied lighting and Ring/ceiling mount geometry.",
                    gt_has_fall=True,
                    gt_has_fallen=True,
                    expected_incident=True,
                    fall_onset_sec=4.0,
                    fallen_start_sec=5.1,
                    fallen_end_sec=40.0,
                    duration_sec=40.0,
                ),
                home_config=_build_room_home(
                    f"cam_mx_01_{vantage}", "hallway", vantage, thresholds
                ),
                frame_script=_trip_forward,
            )
        )

        # ------------------------------------------------------------------
        # 2. Stumbling backward in kitchen -> staggered backward fall + fallen
        # ------------------------------------------------------------------
        seed_counter += 1
        light2: LightingMode = lighting_cycle[(v_idx + 1) % 3]
        c2 = _lighting_conf(light2)

        def _stumble_backward(
            t: float,
            _h: float = stand_h,
            _fy: float = floor_y,
            _uf: float = up_fore,
            _c: float = c2,
        ) -> FrameInferenceResult:
            if t < 4.0:
                box, pose = _make_pose(
                    cx=0.58,
                    foot_y=_fy,
                    height=_h,
                    torso_angle_deg=-3.0,
                    foreshortening=_uf,
                    conf=_c,
                )
            elif t < 5.5:
                # 1.5s stumble stagger then backward collapse
                p = (t - 4.0) / 1.5
                wobble = -15.0 * math.sin(p * math.pi)
                box, pose = _make_pose(
                    cx=0.58 - 0.05 * p,
                    foot_y=_fy,
                    height=_h * (1.0 - 0.50 * (p**2)),
                    torso_angle_deg=wobble - 76.0 * (p**2),
                    foreshortening=_uf * (1.0 - 0.3 * p),
                    squat_factor=1.0 - 0.65 * (p**2),
                    conf=_c,
                )
            else:
                box, pose = _make_pose(
                    cx=0.53, foot_y=_fy, height=_h, torso_angle_deg=-83.0, conf=_c
                )
            return FrameInferenceResult(
                persons=[_person_det(box, pose, conf=_c)], inference_ms=0.3, model_name="matrix"
            )

        scenarios.append(
            MatrixScenario(
                prompt=_make_prompt(
                    scenario_id=f"mx_02_stumble_backward_{vantage}",
                    scenario_family="stumble_backward",
                    seed=seed_counter,
                    vantage=vantage,
                    room="kitchen",
                    lighting=light2,
                    age_group="elderly_65_plus",
                    fall_direction="backward",
                    occlusion="open_floor",
                    action_desc="stumbling backward in kitchen, losing balance and falling onto floor, staying down",
                    gap_reason="Staggered backward kitchen stumble with elderly descent cadence.",
                    gt_has_fall=True,
                    gt_has_fallen=True,
                    expected_incident=True,
                    fall_onset_sec=4.0,
                    fallen_start_sec=5.5,
                    fallen_end_sec=42.0,
                    duration_sec=42.0,
                ),
                home_config=_build_room_home(
                    f"cam_mx_02_{vantage}", "kitchen", vantage, thresholds
                ),
                frame_script=_stumble_backward,
            )
        )

        # ------------------------------------------------------------------
        # 3. Falling sideways in living room -> fall + sustained fallen
        # ------------------------------------------------------------------
        seed_counter += 1
        c3 = _lighting_conf("daylight")

        def _fall_sideways(
            t: float,
            _h: float = stand_h,
            _fy: float = floor_y,
            _uf: float = up_fore,
            _c: float = c3,
        ) -> FrameInferenceResult:
            if t < 4.0:
                box, pose = _make_pose(
                    cx=0.62, foot_y=_fy, height=_h, torso_angle_deg=2.0, foreshortening=_uf, conf=_c
                )
            elif t < 5.0:
                p = (t - 4.0) / 1.0
                box, pose = _make_pose(
                    cx=0.62 + 0.06 * p,
                    foot_y=_fy,
                    height=_h * (1.0 - 0.52 * p),
                    torso_angle_deg=82.0 * p,
                    squat_factor=1.0 - 0.65 * p,
                    conf=_c,
                )
            else:
                box, pose = _make_pose(
                    cx=0.68, foot_y=_fy, height=_h, torso_angle_deg=86.0, conf=_c
                )
            return FrameInferenceResult(
                persons=[_person_det(box, pose, conf=_c)], inference_ms=0.3, model_name="matrix"
            )

        scenarios.append(
            MatrixScenario(
                prompt=_make_prompt(
                    scenario_id=f"mx_03_fall_sideways_{vantage}",
                    scenario_family="fall_sideways",
                    seed=seed_counter,
                    vantage=vantage,
                    room="living_room",
                    lighting="daylight",
                    age_group="elderly_65_plus",
                    fall_direction="sideways",
                    occlusion="open_floor",
                    action_desc="standing in living room then collapsing sideways onto open floor and remaining down",
                    gap_reason="Lateral hip-fracture fall profile across 3 camera mount heights.",
                    gt_has_fall=True,
                    gt_has_fallen=True,
                    expected_incident=True,
                    fall_onset_sec=4.0,
                    fallen_start_sec=5.0,
                    fallen_end_sec=40.0,
                    duration_sec=40.0,
                ),
                home_config=_build_room_home(
                    f"cam_mx_03_{vantage}", "living_room", vantage, thresholds
                ),
                frame_script=_fall_sideways,
            )
        )

        # ------------------------------------------------------------------
        # 4. Falling forward along optical axis (foreshortened) -> fall + fallen
        # ------------------------------------------------------------------
        seed_counter += 1
        c4 = _lighting_conf("dim_evening")

        def _fall_forward_axial(
            t: float,
            _h: float = stand_h,
            _fy: float = floor_y,
            _uf: float = up_fore,
            _c: float = c4,
        ) -> FrameInferenceResult:
            if t < 4.0:
                box, pose = _make_pose(
                    cx=0.60, foot_y=_fy, height=_h, torso_angle_deg=1.0, foreshortening=_uf, conf=_c
                )
            elif t < 5.0:
                p = (t - 4.0) / 1.0
                box, pose = _make_pose(
                    cx=0.60,
                    foot_y=_fy,
                    height=_h,
                    torso_angle_deg=4.0,
                    foreshortening=_uf * (1.0 - 0.70 * p),
                    squat_factor=1.0 - 0.80 * p,
                    conf=_c,
                )
            else:
                box, pose = _make_pose(
                    cx=0.60,
                    foot_y=_fy,
                    height=_h,
                    torso_angle_deg=4.0,
                    foreshortening=0.25,
                    squat_factor=0.18,
                    conf=_c,
                )
            return FrameInferenceResult(
                persons=[_person_det(box, pose, conf=_c)], inference_ms=0.3, model_name="matrix"
            )

        scenarios.append(
            MatrixScenario(
                prompt=_make_prompt(
                    scenario_id=f"mx_04_fall_forward_axial_{vantage}",
                    scenario_family="fall_forward_axial",
                    seed=seed_counter,
                    vantage=vantage,
                    room="hallway",
                    lighting="dim_evening",
                    age_group="elderly_65_plus",
                    fall_direction="forward",
                    occlusion="open_floor",
                    action_desc="falling straight forward toward camera lens with strong 2D torso foreshortening",
                    gap_reason="Optical-axis fall where 2D torso angle remains near vertical.",
                    gt_has_fall=True,
                    gt_has_fallen=True,
                    expected_incident=True,
                    fall_onset_sec=4.0,
                    fallen_start_sec=5.0,
                    fallen_end_sec=40.0,
                    duration_sec=40.0,
                ),
                home_config=_build_room_home(
                    f"cam_mx_04_{vantage}", "hallway", vantage, thresholds
                ),
                frame_script=_fall_forward_axial,
            )
        )

        # ------------------------------------------------------------------
        # 5. Rolling off a couch onto floor -> slow fall + sustained fallen
        # ------------------------------------------------------------------
        seed_counter += 1
        couch_y = 0.58 if vantage != "ceiling_top" else 0.48
        c5 = _lighting_conf("ir_night")

        def _roll_off_couch(
            t: float,
            _h: float = stand_h,
            _cy: float = couch_y,
            _fy: float = floor_y,
            _c: float = c5,
        ) -> FrameInferenceResult:
            if t < 6.0:
                # Lying safely elevated on couch zone (x in [0.06, 0.38])
                box, pose = _make_pose(
                    cx=0.22, foot_y=_cy, height=_h * 0.72, torso_angle_deg=82.0, conf=_c
                )
            elif t < 7.8:
                # Rolling off couch onto floor beside couch (x moves to 0.50, y drops to floor_y)
                p = (t - 6.0) / 1.8
                box, pose = _make_pose(
                    cx=0.22 + 0.32 * p,
                    foot_y=_cy + (_fy - _cy) * p,
                    height=_h * (0.72 + 0.28 * p),
                    torso_angle_deg=84.0,
                    conf=_c,
                )
            else:
                # Motionless on floor outside couch zone
                box, pose = _make_pose(
                    cx=0.54, foot_y=_fy, height=_h, torso_angle_deg=85.0, conf=_c
                )
            return FrameInferenceResult(
                persons=[_person_det(box, pose, conf=_c)], inference_ms=0.3, model_name="matrix"
            )

        scenarios.append(
            MatrixScenario(
                prompt=_make_prompt(
                    scenario_id=f"mx_05_roll_off_couch_{vantage}",
                    scenario_family="roll_off_couch",
                    seed=seed_counter,
                    vantage=vantage,
                    room="living_room",
                    lighting="ir_night",
                    age_group="elderly_65_plus",
                    fall_direction="sideways",
                    occlusion="open_floor",
                    action_desc="sleeping on couch then slowly rolling off onto living room floor and staying down",
                    gap_reason="OmniFall has no rolling-off-couch class; tests transition from furniture zone to floor.",
                    gt_has_fall=False,  # slow roll, primarily a sustained fallen-state test
                    gt_has_fallen=True,
                    expected_incident=True,
                    fall_onset_sec=6.0,
                    fallen_start_sec=7.8,
                    fallen_end_sec=45.0,
                    duration_sec=45.0,
                ),
                home_config=_build_room_home(
                    f"cam_mx_05_{vantage}", "living_room", vantage, thresholds
                ),
                frame_script=_roll_off_couch,
            )
        )

        # ------------------------------------------------------------------
        # 6. Occluded fall beside bed -> fallen with occluded ankles & flicker
        # ------------------------------------------------------------------
        seed_counter += 1
        c6 = _lighting_conf("ir_night")

        def _occluded_beside_bed(
            t: float,
            _h: float = stand_h,
            _fy: float = floor_y,
            _c: float = c6,
        ) -> FrameInferenceResult:
            if 18.0 <= t < 21.5:
                return FrameInferenceResult(persons=[], inference_ms=0.3, model_name="matrix")
            box, pose = _make_pose(
                cx=0.56,
                foot_y=_fy,
                height=_h,
                torso_angle_deg=80.0,
                conf=_c,
                occlude_ankles=True,
            )
            return FrameInferenceResult(
                persons=[_person_det(box, pose, conf=_c)], inference_ms=0.3, model_name="matrix"
            )

        scenarios.append(
            MatrixScenario(
                prompt=_make_prompt(
                    scenario_id=f"mx_06_occluded_beside_bed_{vantage}",
                    scenario_family="occluded_beside_bed",
                    seed=seed_counter,
                    vantage=vantage,
                    room="bedroom",
                    lighting="ir_night",
                    age_group="elderly_65_plus",
                    fall_direction="sideways",
                    occlusion="occluded",
                    action_desc="lying fallen on bedroom floor beside bed with legs occluded and 3.5s detection dropout",
                    gap_reason="Partial furniture occlusion + track-ID flicker in dark bedroom.",
                    gt_has_fall=False,
                    gt_has_fallen=True,
                    expected_incident=True,
                    fall_onset_sec=0.0,
                    fallen_start_sec=0.0,
                    fallen_end_sec=65.0,
                    duration_sec=65.0,
                ),
                home_config=_build_room_home(
                    f"cam_mx_06_{vantage}", "bedroom", vantage, thresholds
                ),
                frame_script=_occluded_beside_bed,
            )
        )

        # ------------------------------------------------------------------
        # 7. HARD NEGATIVE: Sleeping on a couch (must NOT alert)
        # ------------------------------------------------------------------
        seed_counter += 1
        c7 = _lighting_conf("dim_evening")

        def _sleep_on_couch(
            t: float,
            _h: float = stand_h,
            _cy: float = couch_y,
            _c: float = c7,
        ) -> FrameInferenceResult:
            del t
            box, pose = _make_pose(
                cx=0.21, foot_y=_cy, height=_h * 0.70, torso_angle_deg=82.0, conf=_c
            )
            return FrameInferenceResult(
                persons=[_person_det(box, pose, conf=_c)], inference_ms=0.3, model_name="matrix"
            )

        scenarios.append(
            MatrixScenario(
                prompt=_make_prompt(
                    scenario_id=f"mx_07_neg_sleep_on_couch_{vantage}",
                    scenario_family="neg_sleep_on_couch",
                    seed=seed_counter,
                    vantage=vantage,
                    room="living_room",
                    lighting="dim_evening",
                    age_group="elderly_65_plus",
                    fall_direction="none",
                    occlusion="open_floor",
                    action_desc="napping horizontally on living room couch for 60s",
                    gap_reason="OmniFall has no sleeping-on-couch distinction; core hard negative.",
                    gt_has_fall=False,
                    gt_has_fallen=False,
                    expected_incident=False,
                    fall_onset_sec=None,
                    fallen_start_sec=None,
                    fallen_end_sec=None,
                    duration_sec=60.0,
                ),
                home_config=_build_room_home(
                    f"cam_mx_07_{vantage}", "living_room", vantage, thresholds
                ),
                frame_script=_sleep_on_couch,
            )
        )

        # ------------------------------------------------------------------
        # 8. HARD NEGATIVE: Sitting down hard on chair/couch (must NOT alert)
        # ------------------------------------------------------------------
        seed_counter += 1
        c8 = _lighting_conf("daylight")

        def _sit_down_hard(
            t: float,
            _h: float = stand_h,
            _cy: float = couch_y,
            _uf: float = up_fore,
            _c: float = c8,
        ) -> FrameInferenceResult:
            if t < 4.0:
                box, pose = _make_pose(
                    cx=0.22,
                    foot_y=_cy + 0.08,
                    height=_h,
                    torso_angle_deg=3.0,
                    foreshortening=_uf,
                    conf=_c,
                )
            elif t < 4.7:
                # Rapid 0.7s plop into seated upright posture on couch
                p = (t - 4.0) / 0.7
                box, pose = _make_pose(
                    cx=0.22,
                    foot_y=_cy + 0.08 - 0.06 * p,
                    height=_h * (1.0 - 0.25 * p),
                    torso_angle_deg=10.0 * p,
                    foreshortening=_uf,
                    squat_factor=1.0 - 0.45 * p,
                    conf=_c,
                )
            else:
                box, pose = _make_pose(
                    cx=0.22,
                    foot_y=_cy + 0.02,
                    height=_h * 0.75,
                    torso_angle_deg=10.0,
                    foreshortening=_uf,
                    squat_factor=0.55,
                    conf=_c,
                )
            return FrameInferenceResult(
                persons=[_person_det(box, pose, conf=_c)], inference_ms=0.3, model_name="matrix"
            )

        scenarios.append(
            MatrixScenario(
                prompt=_make_prompt(
                    scenario_id=f"mx_08_neg_sit_down_hard_{vantage}",
                    scenario_family="neg_sit_down_hard",
                    seed=seed_counter,
                    vantage=vantage,
                    room="living_room",
                    lighting="daylight",
                    age_group="elderly_65_plus",
                    fall_direction="none",
                    occlusion="open_floor",
                    action_desc="plopping down hard onto living room couch and remaining seated",
                    gap_reason="High vertical descent velocity without horizontal collapse; classic hard negative.",
                    gt_has_fall=False,
                    gt_has_fallen=False,
                    expected_incident=False,
                    fall_onset_sec=None,
                    fallen_start_sec=None,
                    fallen_end_sec=None,
                    duration_sec=50.0,
                ),
                home_config=_build_room_home(
                    f"cam_mx_08_{vantage}", "living_room", vantage, thresholds
                ),
                frame_script=_sit_down_hard,
            )
        )

        # ------------------------------------------------------------------
        # 9. HARD NEGATIVE: Lying down deliberately in bed (must NOT alert)
        # ------------------------------------------------------------------
        seed_counter += 1
        bed_y = 0.56 if vantage != "ceiling_top" else 0.46
        c9 = _lighting_conf("dim_evening")

        def _deliberate_lie_down(
            t: float,
            _h: float = stand_h,
            _by: float = bed_y,
            _uf: float = up_fore,
            _c: float = c9,
        ) -> FrameInferenceResult:
            if t < 4.0:
                box, pose = _make_pose(
                    cx=0.28,
                    foot_y=_by + 0.06,
                    height=_h * 0.85,
                    torso_angle_deg=5.0,
                    foreshortening=_uf,
                    conf=_c,
                )
            elif t < 9.0:
                # Slow controlled 5s lie-down onto bed
                p = (t - 4.0) / 5.0
                box, pose = _make_pose(
                    cx=0.28,
                    foot_y=_by + 0.06 * (1.0 - p),
                    height=_h * 0.78,
                    torso_angle_deg=5.0 + 78.0 * p,
                    conf=_c,
                )
            else:
                box, pose = _make_pose(
                    cx=0.28, foot_y=_by, height=_h * 0.75, torso_angle_deg=84.0, conf=_c
                )
            return FrameInferenceResult(
                persons=[_person_det(box, pose, conf=_c)], inference_ms=0.3, model_name="matrix"
            )

        scenarios.append(
            MatrixScenario(
                prompt=_make_prompt(
                    scenario_id=f"mx_09_neg_deliberate_lie_down_{vantage}",
                    scenario_family="neg_deliberate_lie_down",
                    seed=seed_counter,
                    vantage=vantage,
                    room="bedroom",
                    lighting="dim_evening",
                    age_group="elderly_65_plus",
                    fall_direction="none",
                    occlusion="open_floor",
                    action_desc="slowly and deliberately lying down onto bedroom bed for sleep",
                    gap_reason="Intentional lie-down onto bed surface must never trigger DOWN_STATE.",
                    gt_has_fall=False,
                    gt_has_fallen=False,
                    expected_incident=False,
                    fall_onset_sec=None,
                    fallen_start_sec=None,
                    fallen_end_sec=None,
                    duration_sec=60.0,
                ),
                home_config=_build_room_home(
                    f"cam_mx_09_{vantage}", "bedroom", vantage, thresholds
                ),
                frame_script=_deliberate_lie_down,
            )
        )

        # ------------------------------------------------------------------
        # 10. Getting up after a fall (self-recovery -> NEAR_MISS, no alert)
        # ------------------------------------------------------------------
        seed_counter += 1
        c10 = _lighting_conf("daylight")

        def _get_up_after_fall(
            t: float,
            _h: float = stand_h,
            _fy: float = floor_y,
            _uf: float = up_fore,
            _c: float = c10,
        ) -> FrameInferenceResult:
            if t < 4.0:
                box, pose = _make_pose(
                    cx=0.60, foot_y=_fy, height=_h, torso_angle_deg=2.0, foreshortening=_uf, conf=_c
                )
            elif t < 5.0:
                p = (t - 4.0) / 1.0
                box, pose = _make_pose(
                    cx=0.60,
                    foot_y=_fy,
                    height=_h * (1.0 - 0.50 * p),
                    torso_angle_deg=82.0 * p,
                    squat_factor=1.0 - 0.65 * p,
                    conf=_c,
                )
            elif t < 7.0:
                # Brief 2s down on floor
                box, pose = _make_pose(
                    cx=0.60, foot_y=_fy, height=_h, torso_angle_deg=82.0, conf=_c
                )
            elif t < 9.5:
                # Steadily rising back to standing over 2.5s
                p = (t - 7.0) / 2.5
                box, pose = _make_pose(
                    cx=0.60,
                    foot_y=_fy,
                    height=_h,
                    torso_angle_deg=82.0 * (1.0 - p),
                    foreshortening=_uf,
                    squat_factor=0.35 + 0.65 * p,
                    conf=_c,
                )
            else:
                box, pose = _make_pose(
                    cx=0.60, foot_y=_fy, height=_h, torso_angle_deg=2.0, foreshortening=_uf, conf=_c
                )
            return FrameInferenceResult(
                persons=[_person_det(box, pose, conf=_c)], inference_ms=0.3, model_name="matrix"
            )

        scenarios.append(
            MatrixScenario(
                prompt=_make_prompt(
                    scenario_id=f"mx_10_recover_after_fall_{vantage}",
                    scenario_family="recover_after_fall",
                    seed=seed_counter,
                    vantage=vantage,
                    room="kitchen",
                    lighting="daylight",
                    age_group="middle_aged_35_64",
                    fall_direction="forward",
                    occlusion="open_floor",
                    action_desc="slipping onto kitchen floor then pushing back up to standing within 4 seconds",
                    gap_reason="Tests NEAR_MISS self-recovery suppression before incident confirmation.",
                    gt_has_fall=True,
                    gt_has_fallen=False,
                    expected_incident=False,
                    fall_onset_sec=4.0,
                    fallen_start_sec=None,
                    fallen_end_sec=None,
                    duration_sec=35.0,
                ),
                home_config=_build_room_home(
                    f"cam_mx_10_{vantage}", "kitchen", vantage, thresholds
                ),
                frame_script=_get_up_after_fall,
            )
        )

        # ------------------------------------------------------------------
        # 11. Crawling briefly on floor (e.g. searching under table) then standing
        # ------------------------------------------------------------------
        seed_counter += 1
        c11 = _lighting_conf("daylight")

        def _crawl_then_stand(
            t: float,
            _h: float = stand_h,
            _fy: float = floor_y,
            _uf: float = up_fore,
            _c: float = c11,
        ) -> FrameInferenceResult:
            if t < 4.0:
                box, pose = _make_pose(
                    cx=0.52, foot_y=_fy, height=_h, torso_angle_deg=3.0, foreshortening=_uf, conf=_c
                )
            elif t < 12.0:
                # Brief 8s crawling motion across floor (low angle ~48 deg, moving laterally)
                x = 0.52 + 0.02 * (t - 4.0)
                box, pose = _make_pose(
                    cx=x,
                    foot_y=_fy,
                    height=_h * 0.72,
                    torso_angle_deg=46.0,
                    squat_factor=0.35,
                    conf=_c,
                )
            elif t < 15.0:
                p = (t - 12.0) / 3.0
                box, pose = _make_pose(
                    cx=0.68,
                    foot_y=_fy,
                    height=_h,
                    torso_angle_deg=46.0 * (1.0 - p),
                    foreshortening=_uf,
                    squat_factor=0.35 + 0.65 * p,
                    conf=_c,
                )
            else:
                box, pose = _make_pose(
                    cx=0.68, foot_y=_fy, height=_h, torso_angle_deg=2.0, foreshortening=_uf, conf=_c
                )
            return FrameInferenceResult(
                persons=[_person_det(box, pose, conf=_c)], inference_ms=0.3, model_name="matrix"
            )

        scenarios.append(
            MatrixScenario(
                prompt=_make_prompt(
                    scenario_id=f"mx_11_crawl_and_recover_{vantage}",
                    scenario_family="crawl_and_recover",
                    seed=seed_counter,
                    vantage=vantage,
                    room="living_room",
                    lighting="daylight",
                    age_group="middle_aged_35_64",
                    fall_direction="none",
                    occlusion="open_floor",
                    action_desc="getting down to crawl briefly for 8s searching for dropped item, then standing up",
                    gap_reason="Covers OmniFall extended class 14|crawl without triggering false alarm on short recovery.",
                    gt_has_fall=False,
                    gt_has_fallen=False,
                    expected_incident=False,
                    fall_onset_sec=None,
                    fallen_start_sec=None,
                    fallen_end_sec=None,
                    duration_sec=35.0,
                ),
                home_config=_build_room_home(
                    f"cam_mx_11_{vantage}", "living_room", vantage, thresholds
                ),
                frame_script=_crawl_then_stand,
            )
        )

        # ------------------------------------------------------------------
        # 12. Being helped up by another person (caregiver assist)
        # ------------------------------------------------------------------
        seed_counter += 1
        c12 = _lighting_conf("daylight")

        def _helped_up_by_caregiver(
            t: float,
            _h: float = stand_h,
            _fy: float = floor_y,
            _uf: float = up_fore,
            _c: float = c12,
            _tilt: float = tilt,
        ) -> FrameInferenceResult:
            # Resident slips at t=4s, caregiver enters at t=6s, bends to lift at t=7..9s, both upright by t=10s
            persons = []
            if t < 4.0:
                r_box, r_pose = _make_pose(
                    cx=0.56, foot_y=_fy, height=_h, torso_angle_deg=3.0, foreshortening=_uf, conf=_c
                )
            elif t < 5.0:
                p = (t - 4.0) / 1.0
                r_box, r_pose = _make_pose(
                    cx=0.56,
                    foot_y=_fy,
                    height=_h * (1.0 - 0.50 * p),
                    torso_angle_deg=80.0 * p,
                    squat_factor=1.0 - 0.65 * p,
                    conf=_c,
                )
            elif t < 7.0:
                r_box, r_pose = _make_pose(
                    cx=0.56, foot_y=_fy, height=_h, torso_angle_deg=82.0, conf=_c
                )
            elif t < 9.5:
                p = (t - 7.0) / 2.5
                r_box, r_pose = _make_pose(
                    cx=0.56,
                    foot_y=_fy,
                    height=_h,
                    torso_angle_deg=82.0 * (1.0 - p),
                    foreshortening=_uf,
                    squat_factor=0.35 + 0.65 * p,
                    conf=_c,
                )
            else:
                r_box, r_pose = _make_pose(
                    cx=0.56, foot_y=_fy, height=_h, torso_angle_deg=2.0, foreshortening=_uf, conf=_c
                )
            persons.append(_person_det(r_box, r_pose, conf=_c))

            # Helper walks in from right (x=0.82 -> 0.68), bends gently (38 deg), then stands upright
            if t >= 5.5:
                if t < 7.0:
                    p = (t - 5.5) / 1.5
                    hx = 0.82 - 0.12 * p
                    h_box, h_pose = _make_pose(
                        cx=hx,
                        foot_y=_fy,
                        height=_h * 1.02,
                        torso_angle_deg=_tilt * (hx - 0.5),
                        foreshortening=_uf,
                        conf=_c,
                    )
                elif t < 9.5:
                    h_box, h_pose = _make_pose(
                        cx=0.70,
                        foot_y=_fy,
                        height=_h * 1.02,
                        torso_angle_deg=-38.0,
                        squat_factor=0.68,
                        conf=_c,
                    )
                else:
                    h_box, h_pose = _make_pose(
                        cx=0.72,
                        foot_y=_fy,
                        height=_h * 1.02,
                        torso_angle_deg=2.0,
                        foreshortening=_uf,
                        conf=_c,
                    )
                persons.append(_person_det(h_box, h_pose, conf=_c))

            return FrameInferenceResult(persons=persons, inference_ms=0.3, model_name="matrix")

        scenarios.append(
            MatrixScenario(
                prompt=_make_prompt(
                    scenario_id=f"mx_12_helped_up_by_caregiver_{vantage}",
                    scenario_family="helped_up_by_caregiver",
                    seed=seed_counter,
                    vantage=vantage,
                    room="living_room",
                    lighting="daylight",
                    age_group="elderly_65_plus",
                    fall_direction="sideways",
                    occlusion="open_floor",
                    action_desc="elderly resident falls in living room and caregiver quickly helps them back to standing",
                    gap_reason="Multi-person assisted recovery; OmniFall only annotates single-subject clips.",
                    gt_has_fall=True,
                    gt_has_fallen=False,
                    expected_incident=False,
                    fall_onset_sec=4.0,
                    fallen_start_sec=None,
                    fallen_end_sec=None,
                    duration_sec=35.0,
                ),
                home_config=_build_room_home(
                    f"cam_mx_12_{vantage}", "living_room", vantage, thresholds
                ),
                frame_script=_helped_up_by_caregiver,
            )
        )

    return scenarios


def evaluate_matrix_scenario(scenario: MatrixScenario, *, fps: float = 5.0) -> ClipEvalResult:
    """Run one Scenario Matrix case through the unmodified production VisionPipeline."""
    p = scenario.prompt
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    start_ms = clock.now_ms()
    cam_cfg = scenario.home_config.cameras[0]

    engine = _MatrixScriptEngine(scenario.frame_script, start_ms=start_ms)
    pipeline = VisionPipeline(scenario.home_config, engine)
    sm = pipeline.cameras[cam_cfg.camera_id].state_machine
    sm.on_motion_trigger(start_ms, "human")

    dummy_bgr: NDArray[np.uint8] = np.full(
        (64, 64, 3), 35 if p.lighting == "ir_night" else 90, dtype=np.uint8
    )

    dt_sec = 1.0 / fps
    total_steps = round(p.duration_sec * fps)

    frame_times_sec: list[float] = []
    rapid_fall_times: list[float] = []
    floor_down_flags: list[bool] = []
    cluster_id_per_frame: list[set[int]] = []
    all_events: list[TelemetryEvent] = []
    proc_ms: list[float] = []
    person_frames = 0
    max_torso = 0.0
    min_height_ratio = 2.0
    max_descent_vel = 0.0

    for step_idx in range(total_steps):
        ts_ms = clock.now_ms()
        t_sec = (ts_ms - start_ms) / 1000.0
        vf = VideoFrame(
            image_bgr=dummy_bgr,
            metadata=FrameMetadata(
                camera_id=cam_cfg.camera_id,
                home_id=cam_cfg.home_id,
                org_id=cam_cfg.org_id,
                timestamp_ms=ts_ms,
                width=64,
                height=64,
                frame_index=step_idx,
                is_ir_night=p.lighting == "ir_night",
                provider=CameraProvider.REPLAY_FILE,
                has_audio=False,
            ),
        )
        t0 = time.perf_counter()
        res = pipeline.process_frame(vf, include_blurred_snapshots=False)
        proc_ms.append((time.perf_counter() - t0) * 1000.0)

        all_events.extend(res.events)
        if res.tracks:
            person_frames += 1
        for feat in res.features.values():
            max_torso = max(max_torso, feat.torso_angle_deg)
            min_height_ratio = min(min_height_ratio, feat.height_ratio)
            max_descent_vel = max(max_descent_vel, feat.descent_vel_norm_per_sec)

        frame_rapid = any(f.is_rapid_fall_event for f in res.features.values()) or any(
            e.event_type
            in (TelemetryEventType.FALL_SUSPECTED, TelemetryEventType.INCIDENT_TRIGGERED)
            and e.down_tier == DownTier.FALL_EVENT
            for e in res.events
        )
        if frame_rapid:
            rapid_fall_times.append(t_sec)

        cids = {c.cluster_id for c in sm.floor_clusters.clusters}
        is_down = bool(cids) or sm.state in (CameraState.DOWN_SUSPECTED, CameraState.INCIDENT)
        frame_times_sec.append(t_sec)
        floor_down_flags.append(is_down)
        cluster_id_per_frame.append(cids)
        clock.advance(dt_sec)

    suspected = [e for e in all_events if e.event_type == TelemetryEventType.FALL_SUSPECTED]
    incidents = [e for e in all_events if e.event_type == TelemetryEventType.INCIDENT_TRIGGERED]
    pred_suspected = len(suspected) > 0
    pred_incident = len(incidents) > 0
    incident_tier = incidents[0].down_tier.value if incidents else None

    pred_fall = len(rapid_fall_times) > 0
    fall_lat: float | None = None
    if p.gt_has_fall and p.fall_onset_sec is not None:
        matched = [
            t for t in rapid_fall_times if (p.fall_onset_sec - 0.5) <= t <= (p.fall_onset_sec + 4.5)
        ]
        fe_tp = len(matched) > 0
        fe_fp = False
        fe_fn = not fe_tp
        if matched:
            fall_lat = round(max(0.0, min(matched) - p.fall_onset_sec), 2)
    else:
        fe_tp = False
        fe_fp = pred_fall
        fe_fn = False

    gt_is_neg = not p.gt_has_fall and not p.gt_has_fallen
    down_lat: float | None = None
    inc_lat: float | None = None
    fallen_eval_frames = 0
    fallen_active_frames = 0
    cluster_resets = 0

    if p.gt_has_fallen and p.fallen_start_sec is not None and p.fallen_end_sec is not None:
        onset_ref = p.fall_onset_sec if p.fall_onset_sec is not None else p.fallen_start_sec
        settle_t = p.fallen_start_sec + 0.5
        prev_active: bool | None = None
        prev_cids: set[int] = set()
        seen_active = False
        first_down_t: float | None = None
        for t, active, cids in zip(
            frame_times_sec, floor_down_flags, cluster_id_per_frame, strict=True
        ):
            if t < p.fallen_start_sec or t > p.fallen_end_sec:
                continue
            if active and first_down_t is None:
                first_down_t = t
            if t < settle_t:
                continue
            fallen_eval_frames += 1
            if active:
                fallen_active_frames += 1
                if (seen_active and prev_active is False) or (
                    seen_active and prev_cids and cids and prev_cids.isdisjoint(cids)
                ):
                    cluster_resets += 1
                seen_active = True
            prev_active = active
            prev_cids = cids

        fs_tp = pred_incident
        fs_fp = False
        fs_fn = not fs_tp
        if first_down_t is not None:
            down_lat = round(max(0.0, first_down_t - onset_ref), 2)
        if pred_incident:
            inc_t = (incidents[0].timestamp_ms - start_ms) / 1000.0
            inc_lat = round(max(0.0, inc_t - onset_ref), 2)
    else:
        fs_tp = False
        # For non-fallen scenarios (including hard negatives and quick recoveries), an INCIDENT is an FP
        fs_fp = pred_incident and not p.expected_incident
        fs_fn = False

    pers_acc = (
        round(fallen_active_frames / fallen_eval_frames, 4) if fallen_eval_frames > 0 else None
    )

    return ClipEvalResult(
        clip_id=p.scenario_id,
        dataset="hearthguard_scenario_matrix",
        split_name="scenario_matrix",
        viewpoint=p.camera_vantage,
        room_type=p.room_type,
        age_group=p.age_group,
        fall_direction=p.fall_direction,
        occlusion=p.occlusion,
        primary_class=p.scenario_family,
        gt_has_fall=p.gt_has_fall,
        gt_has_fallen=p.gt_has_fallen,
        gt_is_negative=gt_is_neg,
        pred_fall_event=pred_fall,
        pred_fallen_state=pred_incident,
        pred_down_suspected=pred_suspected,
        pred_incident_triggered=pred_incident,
        incident_tier=incident_tier,
        fall_event_tp=fe_tp,
        fall_event_fp=fe_fp,
        fall_event_fn=fe_fn,
        fallen_state_tp=fs_tp,
        fallen_state_fp=fs_fp,
        fallen_state_fn=fs_fn,
        fall_event_latency_sec=fall_lat,
        down_state_latency_sec=down_lat,
        incident_latency_sec=inc_lat,
        fallen_eval_frames=fallen_eval_frames,
        fallen_active_frames=fallen_active_frames,
        down_state_persistence_acc=pers_acc,
        cluster_resets_during_fallen=cluster_resets,
        raw_duration_sec=p.duration_sec,
        total_evaluated_sec=p.duration_sec,
        frames_processed=len(frame_times_sec),
        person_detected_frames=person_frames,
        avg_pipeline_ms=round(statistics.mean(proc_ms), 3) if proc_ms else 0.0,
        audio_packets_decoded=0,
        max_torso_angle_deg=round(max_torso, 1),
        min_height_ratio=round(min_height_ratio if min_height_ratio < 2.0 else 0.0, 3),
        max_descent_vel=round(max_descent_vel, 3),
        furniture_detected_frames=0,
    )


def run_scenario_matrix(
    thresholds: DetectionThresholds | None = None,
) -> SplitEvalMetrics:
    """Evaluate the full 36-clip multi-vantage Scenario Matrix through VisionPipeline."""
    scenarios = build_scenario_matrix(thresholds=thresholds)
    results = [evaluate_matrix_scenario(sc) for sc in scenarios]
    return aggregate_split_metrics(
        "scenario_matrix",
        results,
        dataset_revision=GENERATOR_ID,
    )


def export_synthetic_prompts_manifest(out_path: Path) -> Path:
    """Write the reproducible structured-prompt & seed catalog to JSON (no raw video)."""
    scenarios = build_scenario_matrix()
    payload = {
        "generator": GENERATOR_ID,
        "prompt_template": PROMPT_TEMPLATE,
        "total_scenarios": len(scenarios),
        "vantages": ["high_corner_wide", "eye_level_wall", "ceiling_top"],
        "scenarios": [asdict(sc.prompt) for sc in scenarios],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return out_path
