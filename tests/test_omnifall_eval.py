"""Unit & integration tests for OmniFall ingestion, taxonomy mapping, eval runner, and Scenario Matrix."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
from eval.harness import run_eval_suite
from eval.omnifall import (
    OMNIFALL_ID_TO_LABEL,
    OMNIFALL_TO_HEARTHGUARD_MAP,
    TAXONOMY_GAPS,
    HearthGuardTargetState,
    OmniFallClip,
    TemporalSegment,
    aggregate_split_metrics,
    evaluate_omnifall_clip,
)
from eval.report import render_markdown_report, write_eval_reports
from eval.scenario_matrix import (
    build_scenario_matrix,
    export_synthetic_prompts_manifest,
    run_scenario_matrix,
)
from eval.synthetic_scenarios import _make_pose, _person_det, write_synthetic_mp4_clip
from numpy.typing import NDArray
from scripts.fetch_omnifall import (
    OMNIFALL_HF_REVISION,
    OMNIFALL_LICENSE_LEDGER,
    normalize_gmdcsa24_member_path,
    select_stratified_of_syn_paths,
)

from hearthguard_vision.inference.base import FrameInferenceResult


class _FallScriptEngine:
    """Deterministic engine that simulates a fall at t=1.5s followed by motionless floor lie."""

    def __init__(self, start_ms: int, *, simulate_fall: bool) -> None:
        self._start_ms = start_ms
        self._simulate_fall = simulate_fall

    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        del frame_bgr
        t = max(0.0, (timestamp_ms - self._start_ms) / 1000.0)
        if not self._simulate_fall:
            box, pose = _make_pose(cx=0.55, foot_y=0.80, height=0.44, torso_angle_deg=3.0)
            return FrameInferenceResult(
                persons=[_person_det(box, pose)], inference_ms=0.2, model_name="mock"
            )
        if t < 1.5:
            box, pose = _make_pose(cx=0.55, foot_y=0.80, height=0.44, torso_angle_deg=2.0)
        elif t < 2.3:
            p = (t - 1.5) / 0.8
            box, pose = _make_pose(
                cx=0.55,
                foot_y=0.80,
                height=0.44 * (1.0 - 0.55 * p),
                torso_angle_deg=84.0 * p,
                squat_factor=1.0 - 0.65 * p,
            )
        else:
            box, pose = _make_pose(cx=0.55, foot_y=0.80, height=0.44, torso_angle_deg=86.0)
        return FrameInferenceResult(
            persons=[_person_det(box, pose)], inference_ms=0.2, model_name="mock"
        )


def test_omnifall_taxonomy_mapping_and_license_hygiene() -> None:
    assert len(OMNIFALL_HF_REVISION) == 40
    assert len(OMNIFALL_ID_TO_LABEL) == 16
    assert set(OMNIFALL_TO_HEARTHGUARD_MAP.keys()) == set(range(16))

    assert OMNIFALL_TO_HEARTHGUARD_MAP[1].hearthguard_state == HearthGuardTargetState.FALL_EVENT
    assert OMNIFALL_TO_HEARTHGUARD_MAP[2].hearthguard_state == HearthGuardTargetState.FALLEN_STATE
    for hard_neg_id in (3, 4, 5, 6):
        assert (
            OMNIFALL_TO_HEARTHGUARD_MAP[hard_neg_id].hearthguard_state
            == HearthGuardTargetState.HARD_NEGATIVE
        )
    assert OMNIFALL_TO_HEARTHGUARD_MAP[7].hearthguard_state == HearthGuardTargetState.RECOVERY

    gap_scenarios = " ".join(g["scenario"].lower() for g in TAXONOMY_GAPS)
    assert "couch" in gap_scenarios
    assert "blind-spot" in gap_scenarios

    # Verify zero dataset entries allow redistribution or commercial model training
    assert len(OMNIFALL_LICENSE_LEDGER) >= 10
    for entry in OMNIFALL_LICENSE_LEDGER:
        assert entry.evaluation_allowed is True
        assert entry.redistribution_allowed is False
        assert entry.commercial_training_allowed is False


def test_gmdcsa24_path_normalization_and_of_syn_stratification(tmp_path: Path) -> None:
    assert (
        normalize_gmdcsa24_member_path(
            "GMDCSA24-A-Dataset-for-Human-Fall-Detection-in-Videos-master/Subject 1/ADL/01.mp4"
        )
        == "Subject_1/ADL/01"
    )
    assert normalize_gmdcsa24_member_path("repo/Subject_4/Fall/12.mp4") == "Subject_4/Fall/12"
    assert normalize_gmdcsa24_member_path("repo/README.md") is None

    # Create mock OF-Syn metadata + split CSV to test deterministic stratification
    split_dir = tmp_path / "splits" / "syn" / "random"
    split_dir.mkdir(parents=True)
    meta_dir = tmp_path / "videos"
    meta_dir.mkdir(parents=True)

    categories = ("fall", "fallen", "lying", "sitting", "walking")
    elevations = ("high", "top", "eye", "low")
    paths: list[str] = []
    with (meta_dir / "metadata.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            ["path", "age_group", "environment_category", "camera_elevation", "camera_azimuth"]
        )
        for cat in categories:
            for idx, elev in enumerate(elevations):
                p = f"{cat}/{cat}_el_{idx:03d}"
                paths.append(p)
                writer.writerow([p, "elderly_65_plus", "indoor", elev, "front"])

    with (split_dir / "test.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["path"])
        for p in paths:
            writer.writerow([p])

    s1 = select_stratified_of_syn_paths(tmp_path, max_clips=10, seed=42, split="test")
    s2 = select_stratified_of_syn_paths(tmp_path, max_clips=10, seed=42, split="test")
    assert s1 == s2
    assert len(s1) == 10
    assert any(p.startswith("fall/") for p in s1)
    assert any(p.startswith("fallen/") for p in s1)
    assert any(p.startswith("lying/") for p in s1)


def test_evaluate_omnifall_clip_video_only_and_metrics(tmp_path: Path) -> None:
    pos_mp4 = write_synthetic_mp4_clip(tmp_path / "pos.mp4", duration_sec=4.0, fps=10)
    neg_mp4 = write_synthetic_mp4_clip(tmp_path / "neg.mp4", duration_sec=4.0, fps=10)

    pos_clip = OmniFallClip(
        clip_id="GMDCSA24:Subject_4/Fall/01",
        dataset="GMDCSA24",
        path="Subject_4/Fall/01",
        split_name="of-sta-cs",
        video_path=pos_mp4,
        segments=(
            TemporalSegment(0, "walk", 0.0, 1.5),
            TemporalSegment(1, "fall", 1.5, 2.3),
            TemporalSegment(2, "fallen", 2.3, 4.0),
        ),
        viewpoint="high_front",
        room_type="living_room",
        age_group="elderly_65_plus",
        fall_direction="forward",
        occlusion="open_floor",
    )
    neg_clip = OmniFallClip(
        clip_id="GMDCSA24:Subject_4/ADL/01",
        dataset="GMDCSA24",
        path="Subject_4/ADL/01",
        split_name="of-sta-cs",
        video_path=neg_mp4,
        segments=(TemporalSegment(8, "standing", 0.0, 4.0),),
        viewpoint="high_front",
        room_type="living_room",
        age_group="elderly_65_plus",
        fall_direction="unspecified",
        occlusion="open_floor",
    )

    start_ms = 1_764_460_800_000
    pos_res = evaluate_omnifall_clip(
        pos_clip,
        _FallScriptEngine(start_ms, simulate_fall=True),
        target_fps=5.0,
        extend_tail_sec=10.0,
    )
    neg_res = evaluate_omnifall_clip(
        neg_clip,
        _FallScriptEngine(start_ms, simulate_fall=False),
        target_fps=5.0,
        extend_tail_sec=10.0,
    )

    assert pos_res.audio_packets_decoded == 0
    assert neg_res.audio_packets_decoded == 0
    assert pos_res.fall_event_tp is True
    assert pos_res.fallen_state_tp is True
    assert pos_res.pred_incident_triggered is True
    assert pos_res.down_state_persistence_acc is not None
    assert pos_res.down_state_persistence_acc >= 0.90
    assert neg_res.pred_incident_triggered is False
    assert neg_res.fall_event_fp is False

    split = aggregate_split_metrics("of-sta-cs", [pos_res, neg_res])
    assert split.clips_evaluated == 2
    assert split.fall_event.f1 == 1.0
    assert split.fallen_state.f1 == 1.0
    assert split.false_alarm_incident_count == 0
    assert split.video_only_verified is True
    assert len(split.by_viewpoint) == 1
    assert len(split.by_age_group) == 1

    holdout = aggregate_split_metrics("of-itw", [pos_res])
    assert holdout.is_holdout is True

    summary = run_eval_suite()
    md = render_markdown_report(
        summary, split_metrics=[split, holdout], omnifall_revision=OMNIFALL_HF_REVISION
    )
    assert OMNIFALL_HF_REVISION in md
    assert "Wild Holdout Evaluation (OOPS-Fall / OF-ItW" in md
    assert "Domain-Gap Caveat" in md

    md_path, json_path = write_eval_reports(
        summary,
        tmp_path / "reports",
        split_metrics=[split, holdout],
        omnifall_revision=OMNIFALL_HF_REVISION,
    )
    parsed = json.loads(json_path.read_text(encoding="utf-8"))
    assert parsed["omnifall_revision"] == OMNIFALL_HF_REVISION
    assert "of-sta-cs" in parsed["splits"]
    assert "of-itw" in parsed["splits"]
    assert md_path.exists()


def test_scenario_matrix_coverage_and_prompt_reproducibility(tmp_path: Path) -> None:
    scenarios = build_scenario_matrix()
    assert len(scenarios) == 36
    vantages = {s.prompt.camera_vantage for s in scenarios}
    assert vantages == {"high_corner_wide", "eye_level_wall", "ceiling_top"}
    rooms = {s.prompt.room_type for s in scenarios}
    assert rooms == {"living_room", "bedroom", "kitchen", "hallway"}
    lightings = {s.prompt.lighting for s in scenarios}
    assert lightings == {"daylight", "dim_evening", "ir_night"}
    seeds = [s.prompt.seed for s in scenarios]
    assert len(seeds) == len(set(seeds))

    prompts_path = export_synthetic_prompts_manifest(tmp_path / "prompts.json")
    data = json.loads(prompts_path.read_text(encoding="utf-8"))
    assert data["total_scenarios"] == 36

    metrics = run_scenario_matrix()
    assert metrics.clips_evaluated == 36
    assert metrics.fall_event.f1 == 1.0
    assert metrics.fallen_state.f1 == 1.0
    assert metrics.false_alarm_incident_count == 0
    assert metrics.video_only_verified is True


def test_tuning_standing_bend_and_upright_wide_box_do_not_false_trigger() -> None:
    from hearthguard_core.config import DetectionThresholds
    from hearthguard_core.schemas import (
        BoundingBox,
        Keypoint,
        Point2D,
        Pose17,
        TrackedPerson,
        ZoneType,
    )
    from hearthguard_vision.features import PostureFeatureExtractor
    from hearthguard_vision.geometry import GroundPlaneCalibrator, ZoneAssessment

    cal = GroundPlaneCalibrator()
    extractor = PostureFeatureExtractor(cal, DetectionThresholds())
    floor_zone = ZoneAssessment(
        primary_zone=ZoneType.FLOOR,
        matched_zone_id=None,
        ground_contact=Point2D(x=0.40, y=0.88),
        furniture_overlap_ratio=0.0,
        in_doorway_zones=(),
        on_elevated_furniture=False,
    )

    # 1. Standing tall on both feet (bh=0.60, ar=0.45, hip at y=0.52 -> leg_fraction=0.60) bending torso forward
    kps_bend = [Keypoint(x=0.40, y=0.52, confidence=0.85) for _ in range(17)]
    kps_bend[5] = Keypoint(x=0.35, y=0.56, confidence=0.85)
    kps_bend[6] = Keypoint(x=0.37, y=0.56, confidence=0.85)
    kps_bend[11] = Keypoint(x=0.41, y=0.50, confidence=0.85)
    kps_bend[12] = Keypoint(x=0.43, y=0.50, confidence=0.85)
    kps_bend[15] = Keypoint(x=0.40, y=0.88, confidence=0.85)
    kps_bend[16] = Keypoint(x=0.42, y=0.88, confidence=0.85)
    bend_track = TrackedPerson(
        track_id=1,
        bbox=BoundingBox(x1=0.28, y1=0.28, x2=0.55, y2=0.88),
        confidence=0.85,
        pose=Pose17(keypoints=tuple(kps_bend)),
    )
    feat_bend = extractor.extract(bend_track, floor_zone, timestamp_ms=1000)
    assert not feat_bend.is_horizontal_collapsed
    assert not feat_bend.is_rapid_fall_event

    # 2. Seated upright with outstretched arms (wide bbox ar=1.25, vertical torso angle ~0 deg)
    kps_sit = [Keypoint(x=0.50, y=0.40, confidence=0.85) for _ in range(17)]
    kps_sit[5] = Keypoint(x=0.46, y=0.42, confidence=0.85)
    kps_sit[6] = Keypoint(x=0.54, y=0.42, confidence=0.85)
    kps_sit[11] = Keypoint(x=0.47, y=0.66, confidence=0.85)
    kps_sit[12] = Keypoint(x=0.53, y=0.66, confidence=0.85)
    kps_sit[15] = Keypoint(x=0.47, y=0.80, confidence=0.85)
    kps_sit[16] = Keypoint(x=0.53, y=0.80, confidence=0.85)
    wide_sit_track = TrackedPerson(
        track_id=2,
        bbox=BoundingBox(x1=0.25, y1=0.40, x2=0.75, y2=0.80),
        confidence=0.85,
        pose=Pose17(keypoints=tuple(kps_sit)),
    )
    feat_sit = extractor.extract(wide_sit_track, floor_zone, timestamp_ms=1200)
    assert not feat_sit.is_horizontal_collapsed


def test_tuning_ceiling_cold_start_calibration_and_impact_settle_bridge() -> None:
    from hearthguard_core.config import DetectionThresholds
    from hearthguard_core.schemas import Point2D, TrackedPerson, ZoneType
    from hearthguard_vision.features import PostureFeatureExtractor
    from hearthguard_vision.geometry import GroundPlaneCalibrator, ZoneAssessment

    cal = GroundPlaneCalibrator()
    extractor = PostureFeatureExtractor(cal, DetectionThresholds())
    pt = Point2D(x=0.55, y=0.72)
    prior_h = cal.expected_standing_height(pt)
    assert prior_h > 0.38

    floor_zone = ZoneAssessment(
        primary_zone=ZoneType.FLOOR,
        matched_zone_id=None,
        ground_contact=pt,
        furniture_overlap_ratio=0.0,
        in_doorway_zones=(),
        on_elevated_furniture=False,
    )

    # 4 upright standing frames at compact ceiling-mount scale (height=0.29)
    for i in range(4):
        box, pose = _make_pose(
            cx=0.55, foot_y=0.72, height=0.29, torso_angle_deg=2.0, foreshortening=0.62
        )
        tr = TrackedPerson(track_id=1, bbox=box, confidence=0.90, pose=pose)
        feat = extractor.extract(tr, floor_zone, timestamp_ms=i * 200)
        assert feat.is_clearly_upright

    # Cold-start scale should already adapt downward toward ~0.29 after 3+ samples
    assert cal.expected_standing_height(pt) < 0.34

    # Rapid mid-fall drop at t=1000ms (still < 52 deg), then horizontal sprawl 600ms later
    drop_box, drop_pose = _make_pose(
        cx=0.55, foot_y=0.72, height=0.20, torso_angle_deg=35.0, squat_factor=0.25
    )
    extractor.extract(
        TrackedPerson(track_id=1, bbox=drop_box, confidence=0.85, pose=drop_pose),
        floor_zone,
        timestamp_ms=1000,
    )
    land_box, land_pose = _make_pose(cx=0.55, foot_y=0.72, height=0.29, torso_angle_deg=84.0)
    feat_land = extractor.extract(
        TrackedPerson(track_id=1, bbox=land_box, confidence=0.85, pose=land_pose),
        floor_zone,
        timestamp_ms=1600,
    )
    assert feat_land.is_horizontal_collapsed
    assert feat_land.is_rapid_fall_event


def test_tuning_auto_furniture_bed_guardrails_in_pipeline() -> None:
    from hearthguard_core.config import CameraConfig, HomeConfig
    from hearthguard_core.schemas import (
        BoundingBox,
        CameraProvider,
        FrameMetadata,
        ObjectDetection,
        PowerSource,
    )
    from hearthguard_ring_client.source import VideoFrame
    from hearthguard_vision.inference.base import COCO_BED_ID, COCO_CHAIR_ID
    from hearthguard_vision.pipeline import VisionPipeline

    bed_box = BoundingBox(x1=0.10, y1=0.40, x2=0.55, y2=0.82)
    p_box, p_pose = _make_pose(cx=0.32, foot_y=0.56, height=0.30, torso_angle_deg=85.0)
    person_det = _person_det(p_box, p_pose, conf=0.85)

    class _FurnEngine:
        def __init__(self, furn: list[ObjectDetection]) -> None:
            self._furn = furn

        def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
            del frame_bgr, timestamp_ms
            return FrameInferenceResult(
                persons=[person_det], furniture=self._furn, inference_ms=0.1, model_name="test"
            )

    cam = CameraConfig(
        camera_id="c1",
        home_id="h1",
        room_name="bedroom",
        provider=CameraProvider.REPLAY_FILE,
        power_source=PowerSource.WIRED,
        zones=[],
    )
    dummy = np.zeros((16, 16, 3), dtype=np.uint8)

    # High-confidence persistent COCO bed (3+ hits) classifies elevated sleeper as on_elevated_furniture
    high_bed = ObjectDetection(
        class_id=COCO_BED_ID, class_name="bed", confidence=0.60, bbox=bed_box
    )
    pipe = VisionPipeline(
        HomeConfig(home_id="h1", display_name="d", cameras=[cam]), _FurnEngine([high_bed])
    )
    for i in range(4):
        vf = VideoFrame(
            image_bgr=dummy,
            metadata=FrameMetadata(
                camera_id="c1",
                home_id="h1",
                timestamp_ms=1000 + i * 200,
                width=16,
                height=16,
                frame_index=i,
            ),
        )
        res = pipe.process_frame(vf, include_blurred_snapshots=False)
    assert res.zones[1].on_elevated_furniture is True

    # COCO chair must NEVER suppress a horizontal person
    high_chair = ObjectDetection(
        class_id=COCO_CHAIR_ID, class_name="chair", confidence=0.85, bbox=bed_box
    )
    pipe_ch = VisionPipeline(
        HomeConfig(home_id="h1", display_name="d", cameras=[cam]), _FurnEngine([high_chair])
    )
    for i in range(4):
        vf = VideoFrame(
            image_bgr=dummy,
            metadata=FrameMetadata(
                camera_id="c1",
                home_id="h1",
                timestamp_ms=1000 + i * 200,
                width=16,
                height=16,
                frame_index=i,
            ),
        )
        res_ch = pipe_ch.process_frame(vf, include_blurred_snapshots=False)
    assert res_ch.zones[1].on_elevated_furniture is False
