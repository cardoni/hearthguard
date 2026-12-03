"""OmniFall benchmark taxonomy mapping, video-only loader, and VisionPipeline eval runner.

Feeds real OmniFall video clips (OF-Staged CS/CV, OF-Syn, and OOPS-Fall / OF-ItW holdout)
strictly video-only via `ReplayFileFrameSource` (zero audio decode, CA Penal Code §632)
into the unmodified production `VisionPipeline` (`OnnxRtmPoseEngine` + `DtByteTracker` +
`GroundPlaneCalibrator` + `ZoneClassifier` + `PostureFeatureExtractor` + `CameraStateMachine`).
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import statistics
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from scripts.fetch_omnifall import OMNIFALL_HF_REVISION

from hearthguard_core.config import CameraConfig, DetectionThresholds, HomeConfig
from hearthguard_core.schemas import (
    BoundingBox,
    CameraProvider,
    CameraState,
    DownTier,
    FrameMetadata,
    ObjectDetection,
    PowerSource,
    TelemetryEvent,
    TelemetryEventType,
)
from hearthguard_ring_client.replay_source import ReplayFileFrameSource
from hearthguard_ring_client.source import VideoFrame
from hearthguard_vision.inference.base import DetectorPoseEngine, FrameInferenceResult
from hearthguard_vision.pipeline import VisionPipeline

# Verified against `simplexsigil2/omnifall` @ 83572a37b9e3081df8c06a56874b1d1f2a19386c
# (`labels/label2id.csv` and `LABELS.md`, 16-class ECCV 2026 taxonomy).
OMNIFALL_ID_TO_LABEL: dict[int, str] = {
    0: "walk",
    1: "fall",
    2: "fallen",
    3: "sit_down",
    4: "sitting",
    5: "lie_down",
    6: "lying",
    7: "stand_up",
    8: "standing",
    9: "other",
    10: "kneel_down",
    11: "kneeling",
    12: "squat_down",
    13: "squatting",
    14: "crawl",
    15: "jump",
}


class HearthGuardTargetState(StrEnum):
    """Target HearthGuard semantic states mapped from OmniFall's 16-class taxonomy."""

    FALL_EVENT = "fall_event_fast_collapse"
    FALLEN_STATE = "fallen_state_sustained_persistence"
    HARD_NEGATIVE = "hard_negative_must_not_alert"
    HARD_NEGATIVE_ADL = "hard_negative_brief_adl"
    RECOVERY = "recovery_stand_up"
    SAFE_UPRIGHT = "safe_upright_activity"
    AMBIGUOUS_FLOOR = "ambiguous_floor_locomotion"
    BLIND_SPOT = "blind_spot_disappearance"


@dataclass(frozen=True)
class TaxonomyMappingEntry:
    omnifall_id: int
    omnifall_label: str
    motion_type: str
    hearthguard_state: HearthGuardTargetState
    hearthguard_tier: str
    notes: str


OMNIFALL_TO_HEARTHGUARD_MAP: dict[int, TaxonomyMappingEntry] = {
    0: TaxonomyMappingEntry(
        0,
        "walk",
        "dynamic",
        HearthGuardTargetState.SAFE_UPRIGHT,
        "ACTIVE",
        "Normal upright locomotion; feeds online GroundPlaneCalibrator.",
    ),
    1: TaxonomyMappingEntry(
        1,
        "fall",
        "dynamic",
        HearthGuardTargetState.FALL_EVENT,
        "FALL_EVENT",
        "Fast-collapse tier: rapid vertical descent + horizontal/axial posture.",
    ),
    2: TaxonomyMappingEntry(
        2,
        "fallen",
        "static",
        HearthGuardTargetState.FALLEN_STATE,
        "TIER1_OPEN_FLOOR / TIER2_AMBIGUOUS",
        "Sustained-persistence tier: DOWN_STATE floor cluster must remain continuously active.",
    ),
    3: TaxonomyMappingEntry(
        3,
        "sit_down",
        "dynamic",
        HearthGuardTargetState.HARD_NEGATIVE,
        "NONE",
        "Hard negative: sitting down on chair/bed/couch must NOT trigger FALL_EVENT or DOWN_STATE.",
    ),
    4: TaxonomyMappingEntry(
        4,
        "sitting",
        "static",
        HearthGuardTargetState.HARD_NEGATIVE,
        "NONE",
        "Hard negative: static seated posture must NOT trigger DOWN_STATE.",
    ),
    5: TaxonomyMappingEntry(
        5,
        "lie_down",
        "dynamic",
        HearthGuardTargetState.HARD_NEGATIVE,
        "NONE",
        "Hard negative: controlled intentional lie-down must NOT trigger FALL_EVENT or DOWN_STATE.",
    ),
    6: TaxonomyMappingEntry(
        6,
        "lying",
        "static",
        HearthGuardTargetState.HARD_NEGATIVE,
        "NONE",
        "Hard negative: intentional lying (bed/couch/rest) must NOT trigger DOWN_STATE.",
    ),
    7: TaxonomyMappingEntry(
        7,
        "stand_up",
        "dynamic",
        HearthGuardTargetState.RECOVERY,
        "NEAR_MISS / STOOD_BACK_UP",
        "Rising from fallen/lying/sitting; cancels DOWN_SUSPECTED or emits STOOD_BACK_UP.",
    ),
    8: TaxonomyMappingEntry(
        8,
        "standing",
        "static",
        HearthGuardTargetState.SAFE_UPRIGHT,
        "ACTIVE",
        "Static upright posture; safe.",
    ),
    9: TaxonomyMappingEntry(
        9,
        "other",
        "dynamic",
        HearthGuardTargetState.SAFE_UPRIGHT,
        "ACTIVE",
        "Other non-fall daily activities; safe.",
    ),
    10: TaxonomyMappingEntry(
        10,
        "kneel_down",
        "dynamic",
        HearthGuardTargetState.HARD_NEGATIVE_ADL,
        "NONE",
        "Extended class (OF-ItW/OF-Syn): brief kneeling transition must NOT trigger FALL_EVENT.",
    ),
    11: TaxonomyMappingEntry(
        11,
        "kneeling",
        "static",
        HearthGuardTargetState.HARD_NEGATIVE_ADL,
        "NONE",
        "Extended class: brief kneeling ADL must NOT alert (< Tier-2 45s persistence).",
    ),
    12: TaxonomyMappingEntry(
        12,
        "squat_down",
        "dynamic",
        HearthGuardTargetState.HARD_NEGATIVE_ADL,
        "NONE",
        "Extended class: brief squatting transition must NOT trigger FALL_EVENT.",
    ),
    13: TaxonomyMappingEntry(
        13,
        "squatting",
        "static",
        HearthGuardTargetState.HARD_NEGATIVE_ADL,
        "NONE",
        "Extended class: brief squatting ADL must NOT alert.",
    ),
    14: TaxonomyMappingEntry(
        14,
        "crawl",
        "dynamic",
        HearthGuardTargetState.AMBIGUOUS_FLOOR,
        "TIER2_AMBIGUOUS",
        "Extended class: low ground locomotion; tracked in scenario matrix separately from upright.",
    ),
    15: TaxonomyMappingEntry(
        15,
        "jump",
        "dynamic",
        HearthGuardTargetState.SAFE_UPRIGHT,
        "ACTIVE",
        "Extended class: vertical jump/hop; safe unless followed by fall/fallen.",
    ),
}

# Explicit taxonomy gaps between OmniFall (16 classes) and HearthGuard deployment scenarios.
TAXONOMY_GAPS: tuple[dict[str, str], ...] = (
    {
        "scenario": "Sleeping on a couch",
        "closest_omnifall_class": "6|lying (no furniture-surface distinction in labels)",
        "gap": "OmniFall does not annotate bed/couch polygons or distinguish couch sleep from floor lying.",
        "mitigation": "Covered by COCO furniture auto-exclusion + Scenario Matrix synthetic clips (3 camera angles).",
    },
    {
        "scenario": "Rolling off a couch / bed onto the floor",
        "closest_omnifall_class": "6|lying -> 1|fall -> 2|fallen",
        "gap": "Slow roll from elevated furniture has low peak vertical descent velocity and partial furniture overlap.",
        "mitigation": "Covered in Scenario Matrix (rolling_off_couch across high-corner, eye-level, ceiling views).",
    },
    {
        "scenario": "Sitting down hard / plopping into armchair",
        "closest_omnifall_class": "3|sit_down -> 4|sitting",
        "gap": "High downward hip velocity without horizontal collapse; classic rapid-descent false-alarm trap.",
        "mitigation": "Covered in Scenario Matrix (hard_sit_down across 3 camera angles).",
    },
    {
        "scenario": "Being helped up by another person (caregiver assist)",
        "closest_omnifall_class": "2|fallen -> 7|stand_up (single-subject focus)",
        "gap": "Multi-person interaction where helper bends down beside fallen resident without triggering second false alert.",
        "mitigation": "Covered in Scenario Matrix (helped_up_by_caregiver across 3 camera angles).",
    },
    {
        "scenario": "Mid-room blind-spot disappearance",
        "closest_omnifall_class": "None (OmniFall assumes subject stays visible)",
        "gap": "No class for vanishing behind furniture without exiting through a doorway polygon.",
        "mitigation": "Covered in Scenario Matrix (blind_spot_disappearance) and CameraStateMachine unit tests.",
    },
    {
        "scenario": "Ring 4-8s pre-roll gap & IR night monochrome optics",
        "closest_omnifall_class": "2|fallen (clip starts after impact)",
        "gap": "Staged benchmarks mostly capture RGB daylight with full pre-fall lead-in.",
        "mitigation": "Covered in Phase 0 suite + Scenario Matrix (dim_evening & ir_night lighting).",
    },
)


@dataclass(frozen=True)
class TemporalSegment:
    label_id: int
    label_name: str
    start_sec: float
    end_sec: float


@dataclass(frozen=True)
class OmniFallClip:
    """Resolved OmniFall video clip with temporal annotations and deployment metadata."""

    clip_id: str
    dataset: str
    path: str
    split_name: str
    video_path: Path
    segments: tuple[TemporalSegment, ...]
    subject_id: int = -1
    camera_id: int = -1
    viewpoint: str = "unknown"
    room_type: str = "unknown"
    age_group: str = "unknown"
    fall_direction: str = "unspecified"
    occlusion: str = "open_floor"

    @property
    def has_fall(self) -> bool:
        return any(s.label_id == 1 for s in self.segments)

    @property
    def has_fallen(self) -> bool:
        return any(s.label_id == 2 for s in self.segments)

    @property
    def is_negative(self) -> bool:
        return not self.has_fall and not self.has_fallen

    @property
    def ends_in_fallen(self) -> bool:
        if not self.segments:
            return False
        last = max(self.segments, key=lambda s: s.end_sec)
        return last.label_id == 2

    @property
    def primary_negative_class(self) -> str:
        if not self.is_negative or not self.segments:
            return "positive"
        # Longest duration segment describes the clip's primary non-fall activity
        longest = max(self.segments, key=lambda s: s.end_sec - s.start_sec)
        return longest.label_name


@dataclass(frozen=True)
class ClipEvalResult:
    """Detailed evaluation outcome for one video clip run through VisionPipeline."""

    clip_id: str
    dataset: str
    split_name: str
    viewpoint: str
    room_type: str
    age_group: str
    fall_direction: str
    occlusion: str
    primary_class: str
    gt_has_fall: bool
    gt_has_fallen: bool
    gt_is_negative: bool
    pred_fall_event: bool
    pred_fallen_state: bool
    pred_down_suspected: bool
    pred_incident_triggered: bool
    incident_tier: str | None
    fall_event_tp: bool
    fall_event_fp: bool
    fall_event_fn: bool
    fallen_state_tp: bool
    fallen_state_fp: bool
    fallen_state_fn: bool
    fall_event_latency_sec: float | None
    down_state_latency_sec: float | None
    incident_latency_sec: float | None
    fallen_eval_frames: int
    fallen_active_frames: int
    down_state_persistence_acc: float | None
    cluster_resets_during_fallen: int
    raw_duration_sec: float
    total_evaluated_sec: float
    frames_processed: int
    person_detected_frames: int
    avg_pipeline_ms: float
    audio_packets_decoded: int
    max_torso_angle_deg: float
    min_height_ratio: float
    max_descent_vel: float
    furniture_detected_frames: int


@dataclass(frozen=True)
class ClassPRF:
    tp: int
    fp: int
    fn: int
    precision: float
    recall: float
    f1: float


@dataclass(frozen=True)
class BreakdownSlice:
    dimension: str
    value: str
    clip_count: int
    fall_event: ClassPRF
    fallen_state: ClassPRF
    down_state_persistence_acc: float | None
    false_alarm_incidents: int
    false_alarm_suspected: int


@dataclass(frozen=True)
class SplitEvalMetrics:
    """Aggregated OmniFall metrics for one split (e.g. of-sta-cs, of-sta-cv, of-syn, of-itw)."""

    split_name: str
    domain: str
    is_holdout: bool
    dataset_revision: str
    clips_evaluated: int
    positive_fall_clips: int
    positive_fallen_clips: int
    negative_clips: int
    total_negative_duration_sec: float
    fall_event: ClassPRF
    fallen_state: ClassPRF
    false_alarm_incident_count: int
    false_alarm_suspected_count: int
    false_alarm_clip_rate: float
    estimated_false_alarms_per_day: float
    estimated_suspected_false_alarms_per_day: float
    median_fall_event_latency_sec: float | None
    median_down_state_latency_sec: float | None
    median_incident_latency_sec: float | None
    down_state_persistence_accuracy: float | None
    total_cluster_resets_during_fallen: int
    avg_pipeline_ms_per_frame: float
    video_only_verified: bool
    by_viewpoint: list[BreakdownSlice] = field(default_factory=list)
    by_room_type: list[BreakdownSlice] = field(default_factory=list)
    by_age_group: list[BreakdownSlice] = field(default_factory=list)
    by_fall_direction: list[BreakdownSlice] = field(default_factory=list)
    by_occlusion: list[BreakdownSlice] = field(default_factory=list)
    clip_results: list[ClipEvalResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _compute_prf(tp: int, fp: int, fn: int) -> ClassPRF:
    precision = tp / (tp + fp) if (tp + fp) > 0 else 1.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 1.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    return ClassPRF(
        tp=tp,
        fp=fp,
        fn=fn,
        precision=round(precision, 4),
        recall=round(recall, 4),
        f1=round(f1, 4),
    )


def _infer_fall_direction(path: str) -> str:
    low = path.lower()
    if "forward" in low:
        return "forward"
    if "backward" in low or "backwards" in low:
        return "backward"
    if "side" in low or "left" in low or "right" in low or "lateral" in low:
        return "sideways"
    return "unspecified"


def _infer_room_type(dataset: str, path: str, meta_row: dict[str, str] | None) -> str:
    if meta_row is not None:
        env = meta_row.get("environment_category", "").strip()
        if env:
            return env
    low = path.lower()
    if dataset == "le2i":
        if "coffee_room" in low:
            return "coffee_room"
        if "home" in low:
            return "home"
        if "lecture_room" in low:
            return "lecture_room"
        if "office" in low:
            return "office"
    if dataset == "OOPS":
        return "in_the_wild"
    return f"indoor_staged_{dataset.lower()}"


def _infer_viewpoint(dataset: str, cam_id: int, meta_row: dict[str, str] | None) -> str:
    if meta_row is not None:
        elev = meta_row.get("camera_elevation", "").strip()
        azim = meta_row.get("camera_azimuth", "").strip()
        if elev:
            return f"{elev}_{azim}" if azim else elev
    if dataset == "OOPS":
        return "in_the_wild"
    if cam_id >= 0:
        return f"{dataset.lower()}_cam{cam_id}"
    return "unspecified"


def _infer_age_group(dataset: str, meta_row: dict[str, str] | None) -> str:
    if meta_row is not None:
        age = meta_row.get("age_group", "").strip()
        if age:
            return age
    if dataset == "OOPS":
        return "unknown_wild"
    return "young_adult_staged"


def _infer_occlusion(dataset: str, path: str) -> str:
    if dataset.lower() == "occu" or "occl" in path.lower():
        return "occluded"
    return "open_floor"


def read_omnifall_revision(omnifall_dir: Path) -> str:
    """Return pinned OmniFall commit SHA recorded in local manifest, or default constant."""
    manifest_path = omnifall_dir / "omnifall_manifest.json"
    if manifest_path.is_file():
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        rev = data.get("hf_revision")
        if isinstance(rev, str) and rev:
            return rev
    return OMNIFALL_HF_REVISION


def _load_of_syn_metadata(omnifall_dir: Path) -> dict[str, dict[str, str]]:
    meta_path = omnifall_dir / "videos" / "metadata.csv"
    if not meta_path.is_file():
        return {}
    out: dict[str, dict[str, str]] = {}
    with meta_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            p = row.get("path", "").strip()
            if p:
                out[p] = row
    return out


def _read_split_set(split_csv: Path) -> list[str]:
    if not split_csv.is_file():
        return []
    paths: list[str] = []
    with split_csv.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            p = row.get("path", "").strip()
            if p:
                paths.append(p)
    return paths


def load_omnifall_split_clips(
    omnifall_dir: Path,
    split_name: str,
    *,
    partition: str = "test",
    max_clips: int = 0,
) -> list[OmniFallClip]:
    """Load locally available OmniFall clips for a canonical split (`of-sta-cs`, `of-sta-cv`, `of-syn`, `of-itw`)."""
    syn_meta = _load_of_syn_metadata(omnifall_dir)

    # Map canonical split name -> list of (dataset_name, label_csv_name, split_csv_relpath)
    split_specs: list[tuple[str, str, str]] = []
    if split_name == "of-sta-cs":
        for ds, slug in (
            ("GMDCSA24", "gmdcsa24"),
            ("caucafall", "caucafall"),
            ("le2i", "le2i"),
            ("edf", "edf"),
            ("occu", "occu"),
            ("mcfd", "mcfd"),
            ("up_fall", "up_fall"),
            ("cmdfall", "cmdfall"),
        ):
            split_specs.append((ds, f"labels/{ds}.csv", f"splits/cs/{slug}/{partition}.csv"))
    elif split_name == "of-sta-cv":
        for ds, slug in (
            ("GMDCSA24", "gmdcsa24"),
            ("caucafall", "caucafall"),
            ("le2i", "le2i"),
            ("edf", "edf"),
            ("occu", "occu"),
            ("mcfd", "mcfd"),
            ("up_fall", "up_fall"),
            ("cmdfall", "cmdfall"),
        ):
            split_specs.append((ds, f"labels/{ds}.csv", f"splits/cv/{slug}/{partition}.csv"))
    elif split_name == "of-syn":
        split_specs.append(("of-syn", "labels/of-syn.csv", f"splits/syn/random/{partition}.csv"))
    elif split_name == "of-itw":
        split_specs.append(("OOPS", "labels/OOPS.csv", f"splits/cs/OOPS/{partition}.csv"))
    else:
        raise ValueError(
            f"Unsupported OmniFall split '{split_name}'. Expected one of: "
            "of-sta-cs, of-sta-cv, of-syn, of-itw."
        )

    clips: list[OmniFallClip] = []
    for ds_name, label_rel, split_rel in split_specs:
        label_path = omnifall_dir / label_rel
        split_path = omnifall_dir / split_rel
        if not label_path.is_file():
            continue

        allowed_order = _read_split_set(split_path)
        allowed_set = set(allowed_order)

        segs_by_path: dict[str, list[TemporalSegment]] = defaultdict(list)
        subj_by_path: dict[str, int] = {}
        cam_by_path: dict[str, int] = {}
        row_meta_by_path: dict[str, dict[str, str]] = {}

        with label_path.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                p = row.get("path", "").strip()
                if not p or (allowed_set and p not in allowed_set):
                    continue
                lid = int(row["label"])
                segs_by_path[p].append(
                    TemporalSegment(
                        label_id=lid,
                        label_name=OMNIFALL_ID_TO_LABEL.get(lid, f"class_{lid}"),
                        start_sec=float(row["start"]),
                        end_sec=float(row["end"]),
                    )
                )
                subj_by_path[p] = int(row.get("subject", "-1"))
                cam_by_path[p] = int(row.get("cam", "-1"))
                if ds_name == "of-syn" and p not in row_meta_by_path:
                    row_meta_by_path[p] = row

        ordered_paths = (
            [p for p in allowed_order if p in segs_by_path]
            if allowed_order
            else sorted(segs_by_path)
        )
        video_root = omnifall_dir / ds_name / "video"
        for p in ordered_paths:
            vid = video_root / f"{p}.mp4"
            if not vid.is_file() or vid.stat().st_size == 0:
                continue
            segs = tuple(sorted(segs_by_path[p], key=lambda s: (s.start_sec, s.end_sec)))
            meta_row = syn_meta.get(p) or row_meta_by_path.get(p)
            clips.append(
                OmniFallClip(
                    clip_id=f"{ds_name}:{p}",
                    dataset=ds_name,
                    path=p,
                    split_name=split_name,
                    video_path=vid,
                    segments=segs,
                    subject_id=subj_by_path.get(p, -1),
                    camera_id=cam_by_path.get(p, -1),
                    viewpoint=_infer_viewpoint(ds_name, cam_by_path.get(p, -1), meta_row),
                    room_type=_infer_room_type(ds_name, p, meta_row),
                    age_group=_infer_age_group(ds_name, meta_row),
                    fall_direction=_infer_fall_direction(p),
                    occlusion=_infer_occlusion(ds_name, p),
                )
            )
            if max_clips > 0 and len(clips) >= max_clips:
                return clips

    return clips


@dataclass(frozen=True)
class _CachedFrameRecord:
    rel_ms: int
    width: int
    height: int
    is_ir_night: bool
    inference: FrameInferenceResult


class _ReplayCachedEngine:
    """Replays exact precomputed real-ONNX FrameInferenceResults into production VisionPipeline."""

    def __init__(self, results_by_ts: dict[int, FrameInferenceResult]) -> None:
        self._by_ts = results_by_ts
        self._last = FrameInferenceResult(persons=[], inference_ms=0.0, model_name="cached-empty")

    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        del frame_bgr
        res = self._by_ts.get(timestamp_ms)
        if res is not None:
            self._last = res
            return res
        return self._last


def _serialize_inference(res: FrameInferenceResult) -> dict[str, object]:
    return {
        "persons": [p.model_dump(mode="json") for p in res.persons],
        "pets": [p.model_dump(mode="json") for p in res.pets],
        "furniture": [f.model_dump(mode="json") for f in res.furniture],
        "tv_boxes": [b.model_dump(mode="json") for b in res.tv_boxes],
        "inference_ms": res.inference_ms,
        "model_name": res.model_name,
    }


def _deserialize_inference(data: dict[str, object]) -> FrameInferenceResult:
    persons_raw = data.get("persons", [])
    pets_raw = data.get("pets", [])
    furn_raw = data.get("furniture", [])
    tv_raw = data.get("tv_boxes", [])
    inf_ms_raw = data.get("inference_ms", 0.0)
    return FrameInferenceResult(
        persons=[ObjectDetection.model_validate(x) for x in persons_raw]
        if isinstance(persons_raw, list)
        else [],
        pets=[ObjectDetection.model_validate(x) for x in pets_raw]
        if isinstance(pets_raw, list)
        else [],
        furniture=[ObjectDetection.model_validate(x) for x in furn_raw]
        if isinstance(furn_raw, list)
        else [],
        tv_boxes=[BoundingBox.model_validate(x) for x in tv_raw]
        if isinstance(tv_raw, list)
        else [],
        inference_ms=float(inf_ms_raw) if isinstance(inf_ms_raw, int | float) else 0.0,
        model_name=str(data.get("model_name", "cached")),
    )


def _clip_cache_path(
    cache_dir: Path,
    clip: OmniFallClip,
    *,
    target_fps: float,
    model_cache_key: str,
) -> Path:
    stat = clip.video_path.stat()
    raw_key = f"{clip.clip_id}|{stat.st_size}|{target_fps:.2f}|{model_cache_key}"
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:24]
    return cache_dir / f"{digest}.json"


def _load_or_run_raw_inference(
    clip: OmniFallClip,
    engine: DetectorPoseEngine,
    *,
    cam_id: str,
    target_fps: float,
    start_ms: int,
    cache_dir: Path | None,
    model_cache_key: str,
) -> tuple[list[_CachedFrameRecord], int]:
    """Decode raw video strictly video-only and run stateless ONNX detector+pose (with optional cache)."""
    cache_file = (
        _clip_cache_path(cache_dir, clip, target_fps=target_fps, model_cache_key=model_cache_key)
        if cache_dir is not None
        else None
    )
    if cache_file is not None and cache_file.is_file():
        payload = json.loads(cache_file.read_text(encoding="utf-8"))
        frames_raw = payload.get("frames", [])
        records = [
            _CachedFrameRecord(
                rel_ms=int(item["rel_ms"]),
                width=int(item["width"]),
                height=int(item["height"]),
                is_ir_night=bool(item["is_ir_night"]),
                inference=_deserialize_inference(item["inference"]),
            )
            for item in frames_raw
        ]
        return records, int(payload.get("audio_packets_decoded", 0))

    source = ReplayFileFrameSource(
        clip.video_path,
        camera_id=cam_id,
        home_id="eval_omnifall",
        extend_long_lie_sec=0.0,
        noise_seed=42,
    )
    records = []
    for vf in source.iter_frames(target_fps=target_fps, start_timestamp_ms=start_ms):
        inf = engine.infer(vf.image_bgr, vf.metadata.timestamp_ms)
        records.append(
            _CachedFrameRecord(
                rel_ms=max(0, vf.metadata.timestamp_ms - start_ms),
                width=vf.metadata.width,
                height=vf.metadata.height,
                is_ir_night=vf.metadata.is_ir_night,
                inference=inf,
            )
        )
    audio_decoded = source.audio_packets_decoded
    if cache_file is not None:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_payload = {
            "clip_id": clip.clip_id,
            "target_fps": target_fps,
            "model_cache_key": model_cache_key,
            "audio_packets_decoded": audio_decoded,
            "frames": [
                {
                    "rel_ms": r.rel_ms,
                    "width": r.width,
                    "height": r.height,
                    "is_ir_night": r.is_ir_night,
                    "inference": _serialize_inference(r.inference),
                }
                for r in records
            ],
        }
        tmp = cache_file.with_suffix(".json.part")
        tmp.write_text(json.dumps(cache_payload), encoding="utf-8")
        tmp.replace(cache_file)
    return records, audio_decoded


def evaluate_omnifall_clip(
    clip: OmniFallClip,
    engine: DetectorPoseEngine,
    *,
    target_fps: float = 5.0,
    extend_tail_sec: float = 20.0,
    thresholds: DetectionThresholds | None = None,
    min_fallen_persist_sec: float = 0.6,
    cache_dir: Path | None = None,
    model_cache_key: str = "default",
) -> ClipEvalResult:
    """Run one OmniFall video clip strictly video-only through the production VisionPipeline."""
    cam_id = re.sub(r"[^a-zA-Z0-9_]+", "_", clip.clip_id)[:48]
    cam_cfg = CameraConfig(
        camera_id=cam_id,
        home_id="eval_omnifall",
        room_name=clip.room_type,
        provider=CameraProvider.REPLAY_FILE,
        power_source=PowerSource.WIRED,
        target_fps=target_fps,
        zones=[],
        thresholds=thresholds or DetectionThresholds(),
    )
    home_cfg = HomeConfig(
        home_id="eval_omnifall",
        display_name="OmniFall Eval",
        cameras=[cam_cfg],
        thresholds=cam_cfg.thresholds,
    )

    start_ms = 1_764_460_800_000
    raw_records, audio_packets_decoded = _load_or_run_raw_inference(
        clip,
        engine,
        cam_id=cam_id,
        target_fps=target_fps,
        start_ms=start_ms,
        cache_dir=cache_dir,
        model_cache_key=model_cache_key,
    )
    # Hard CA Penal Code §632 guarantee: zero audio packets decoded.
    assert audio_packets_decoded == 0

    results_by_ts: dict[int, FrameInferenceResult] = {}
    all_frames_meta: list[tuple[int, int, int, bool]] = []
    for rec in raw_records:
        ts_ms = start_ms + rec.rel_ms
        results_by_ts[ts_ms] = rec.inference
        all_frames_meta.append((ts_ms, rec.width, rec.height, rec.is_ir_night))

    raw_duration_sec = (raw_records[-1].rel_ms / 1000.0) if raw_records else 0.0

    # Uniform frozen-tail extension (applied identically to EVERY clip regardless of label)
    # reuses the final real frame's stateless ONNX detections while advancing the full
    # VisionPipeline (tracker, floor clusters, and DOWN_STATE timers) at target_fps.
    if extend_tail_sec > 0.0 and raw_records:
        last_rec = raw_records[-1]
        last_ts = start_ms + last_rec.rel_ms
        step_ms = round(1000.0 / target_fps)
        extra_steps = round(extend_tail_sec * target_fps)
        for step in range(1, extra_steps + 1):
            ts_ms = last_ts + step * step_ms
            results_by_ts[ts_ms] = last_rec.inference
            all_frames_meta.append((ts_ms, last_rec.width, last_rec.height, last_rec.is_ir_night))

    replay_engine = _ReplayCachedEngine(results_by_ts)
    pipeline = VisionPipeline(home_cfg, replay_engine)
    sm = pipeline.cameras[cam_id].state_machine
    sm.on_motion_trigger(start_ms, "human")

    dummy_bgr: NDArray[np.uint8] = np.zeros((16, 16, 3), dtype=np.uint8)
    frame_times_sec: list[float] = []
    rapid_fall_times: list[float] = []
    floor_down_times: list[float] = []
    floor_down_flags: list[bool] = []
    cluster_id_per_frame: list[set[int]] = []
    all_events: list[TelemetryEvent] = []
    proc_ms: list[float] = []

    person_frames = 0
    furniture_frames = 0
    max_torso = 0.0
    min_height_ratio = 2.0
    max_descent_vel = 0.0

    for idx, (ts_ms, width, height, is_ir) in enumerate(all_frames_meta):
        t_sec = max(0.0, (ts_ms - start_ms) / 1000.0)
        vf = VideoFrame(
            image_bgr=dummy_bgr,
            metadata=FrameMetadata(
                camera_id=cam_id,
                home_id="eval_omnifall",
                org_id="family_default",
                timestamp_ms=ts_ms,
                width=width,
                height=height,
                frame_index=idx,
                is_ir_night=is_ir,
                provider=CameraProvider.REPLAY_FILE,
                has_audio=False,
            ),
        )
        t0 = time.perf_counter()
        res = pipeline.process_frame(vf, include_blurred_snapshots=False)
        proc_ms.append((time.perf_counter() - t0) * 1000.0 + res.inference.inference_ms)

        all_events.extend(res.events)
        if res.tracks:
            person_frames += 1
        if res.inference.furniture:
            furniture_frames += 1

        for feat in res.features.values():
            max_torso = max(max_torso, feat.torso_angle_deg)
            min_height_ratio = min(min_height_ratio, feat.height_ratio)
            max_descent_vel = max(max_descent_vel, feat.descent_vel_norm_per_sec)

        frame_rapid_fall = any(f.is_rapid_fall_event for f in res.features.values()) or any(
            e.event_type
            in (TelemetryEventType.FALL_SUSPECTED, TelemetryEventType.INCIDENT_TRIGGERED)
            and e.down_tier == DownTier.FALL_EVENT
            for e in res.events
        )
        if frame_rapid_fall:
            rapid_fall_times.append(t_sec)

        active_clusters = {c.cluster_id for c in sm.floor_clusters.clusters}
        is_floor_down = bool(active_clusters) or sm.state in (
            CameraState.DOWN_SUSPECTED,
            CameraState.INCIDENT,
        )
        if is_floor_down:
            floor_down_times.append(t_sec)

        frame_times_sec.append(t_sec)
        floor_down_flags.append(is_floor_down)
        cluster_id_per_frame.append(active_clusters)

    total_eval_sec = frame_times_sec[-1] if frame_times_sec else 0.0

    suspected_events = [e for e in all_events if e.event_type == TelemetryEventType.FALL_SUSPECTED]
    incident_events = [
        e for e in all_events if e.event_type == TelemetryEventType.INCIDENT_TRIGGERED
    ]
    pred_down_suspected = len(suspected_events) > 0
    pred_incident = len(incident_events) > 0
    incident_tier = incident_events[0].down_tier.value if incident_events else None

    # --- 1. Fall-event scoring (GT class 1|fall) ---
    fall_segs = [s for s in clip.segments if s.label_id == 1]
    pred_fall_event = len(rapid_fall_times) > 0
    fall_event_latency: float | None = None
    if fall_segs:
        # Match if rapid-fall detection occurred near any GT fall segment
        matched_times = [
            t
            for t in rapid_fall_times
            if any(
                (min(s.start_sec, raw_duration_sec) - 0.5)
                <= t
                <= (min(s.end_sec, raw_duration_sec) + 3.0)
                for s in fall_segs
            )
        ]
        fall_event_tp = len(matched_times) > 0
        fall_event_fp = False
        fall_event_fn = not fall_event_tp
        if matched_times:
            first_onset = min(s.start_sec for s in fall_segs)
            fall_event_latency = round(max(0.0, min(matched_times) - first_onset), 2)
    else:
        fall_event_tp = False
        fall_event_fp = pred_fall_event
        fall_event_fn = False

    # --- 2. Fallen-state scoring (GT class 2|fallen) & DOWN_STATE persistence ---
    fallen_segs = [s for s in clip.segments if s.label_id == 2]
    # Sustained floor-down presence (avoids single-frame detector jitter)
    min_down_frames = max(1, round(min_fallen_persist_sec * target_fps))

    def _longest_down_run_in_window(t_lo: float, t_hi: float) -> tuple[int, float | None]:
        best_run = 0
        cur_run = 0
        first_run_start: float | None = None
        cur_start: float | None = None
        for t, active in zip(frame_times_sec, floor_down_flags, strict=True):
            if t < t_lo or t > t_hi:
                continue
            if active:
                if cur_run == 0:
                    cur_start = t
                cur_run += 1
                if cur_run >= min_down_frames and first_run_start is None:
                    first_run_start = cur_start
                best_run = max(best_run, cur_run)
            else:
                cur_run = 0
                cur_start = None
        return best_run, first_run_start

    overall_best_run, _ = _longest_down_run_in_window(0.0, total_eval_sec + 1.0)
    pred_fallen_state = (
        pred_incident or pred_down_suspected or (overall_best_run >= min_down_frames)
    )

    down_state_latency: float | None = None
    incident_latency: float | None = None
    fallen_eval_frames = 0
    fallen_active_frames = 0
    cluster_resets = 0

    if fallen_segs:
        # Clamp segment end to raw duration (KNOWN_PITFALLS.md #1); if clip ends in fallen,
        # include the uniform tail extension to test sustained DOWN_STATE persistence.
        first_fallen_start = min(s.start_sec for s in fallen_segs)
        onset_ref = min(s.start_sec for s in fall_segs) if fall_segs else first_fallen_start

        matched_down = False
        first_down_t: float | None = None
        for seg in fallen_segs:
            win_start = min(seg.start_sec, raw_duration_sec)
            seg_end_clamped = min(seg.end_sec, raw_duration_sec)
            is_final_fallen = clip.ends_in_fallen and seg == fallen_segs[-1]
            win_end = total_eval_sec if is_final_fallen else (seg_end_clamped + 1.0)
            run_len, run_t = _longest_down_run_in_window(win_start, win_end)
            if run_len >= min_down_frames or pred_incident:
                matched_down = True
                if run_t is not None and (first_down_t is None or run_t < first_down_t):
                    first_down_t = run_t

            # Persistence accuracy: measure after 0.5s settle from fallen.start
            settle_t = win_start + 0.5
            prev_active: bool | None = None
            prev_cids: set[int] = set()
            seen_first_active = False
            for t, active, cids in zip(
                frame_times_sec, floor_down_flags, cluster_id_per_frame, strict=True
            ):
                if t < settle_t or t > win_end:
                    continue
                fallen_eval_frames += 1
                if active:
                    fallen_active_frames += 1
                    if (seen_first_active and prev_active is False) or (
                        seen_first_active and prev_cids and cids and prev_cids.isdisjoint(cids)
                    ):
                        cluster_resets += 1
                    seen_first_active = True
                prev_active = active
                prev_cids = cids

        fallen_state_tp = matched_down
        fallen_state_fp = False
        fallen_state_fn = not matched_down

        if first_down_t is not None:
            down_state_latency = round(max(0.0, first_down_t - onset_ref), 2)
        if pred_incident:
            inc_t = max(0.0, (incident_events[0].timestamp_ms - start_ms) / 1000.0)
            incident_latency = round(max(0.0, inc_t - onset_ref), 2)
    else:
        fallen_state_tp = False
        fallen_state_fp = pred_fallen_state and clip.is_negative
        fallen_state_fn = False
        if fall_segs and pred_incident:
            first_onset = min(s.start_sec for s in fall_segs)
            inc_t = max(0.0, (incident_events[0].timestamp_ms - start_ms) / 1000.0)
            incident_latency = round(max(0.0, inc_t - first_onset), 2)

    persistence_acc = (
        round(fallen_active_frames / fallen_eval_frames, 4) if fallen_eval_frames > 0 else None
    )

    return ClipEvalResult(
        clip_id=clip.clip_id,
        dataset=clip.dataset,
        split_name=clip.split_name,
        viewpoint=clip.viewpoint,
        room_type=clip.room_type,
        age_group=clip.age_group,
        fall_direction=clip.fall_direction,
        occlusion=clip.occlusion,
        primary_class="fall+fallen"
        if (clip.has_fall and clip.has_fallen)
        else (
            "fall"
            if clip.has_fall
            else ("fallen" if clip.has_fallen else clip.primary_negative_class)
        ),
        gt_has_fall=clip.has_fall,
        gt_has_fallen=clip.has_fallen,
        gt_is_negative=clip.is_negative,
        pred_fall_event=pred_fall_event,
        pred_fallen_state=pred_fallen_state,
        pred_down_suspected=pred_down_suspected,
        pred_incident_triggered=pred_incident,
        incident_tier=incident_tier,
        fall_event_tp=fall_event_tp,
        fall_event_fp=fall_event_fp,
        fall_event_fn=fall_event_fn,
        fallen_state_tp=fallen_state_tp,
        fallen_state_fp=fallen_state_fp,
        fallen_state_fn=fallen_state_fn,
        fall_event_latency_sec=fall_event_latency,
        down_state_latency_sec=down_state_latency,
        incident_latency_sec=incident_latency,
        fallen_eval_frames=fallen_eval_frames,
        fallen_active_frames=fallen_active_frames,
        down_state_persistence_acc=persistence_acc,
        cluster_resets_during_fallen=cluster_resets,
        raw_duration_sec=round(raw_duration_sec, 2),
        total_evaluated_sec=round(total_eval_sec, 2),
        frames_processed=len(frame_times_sec),
        person_detected_frames=person_frames,
        avg_pipeline_ms=round(statistics.mean(proc_ms), 2) if proc_ms else 0.0,
        audio_packets_decoded=audio_packets_decoded,
        max_torso_angle_deg=round(max_torso, 1),
        min_height_ratio=round(min_height_ratio if min_height_ratio < 2.0 else 0.0, 3),
        max_descent_vel=round(max_descent_vel, 3),
        furniture_detected_frames=furniture_frames,
    )


def _compute_breakdown(
    results: list[ClipEvalResult],
    dimension: str,
    attr: str,
) -> list[BreakdownSlice]:
    groups: dict[str, list[ClipEvalResult]] = defaultdict(list)
    for r in results:
        groups[str(getattr(r, attr))].append(r)

    slices: list[BreakdownSlice] = []
    for val in sorted(groups):
        items = groups[val]
        fe = _compute_prf(
            tp=sum(1 for x in items if x.fall_event_tp),
            fp=sum(1 for x in items if x.fall_event_fp),
            fn=sum(1 for x in items if x.fall_event_fn),
        )
        fs = _compute_prf(
            tp=sum(1 for x in items if x.fallen_state_tp),
            fp=sum(1 for x in items if x.fallen_state_fp),
            fn=sum(1 for x in items if x.fallen_state_fn),
        )
        tot_eval = sum(x.fallen_eval_frames for x in items)
        tot_act = sum(x.fallen_active_frames for x in items)
        pers = round(tot_act / tot_eval, 4) if tot_eval > 0 else None
        fa_inc = sum(1 for x in items if x.gt_is_negative and x.pred_incident_triggered)
        fa_sus = sum(
            1
            for x in items
            if x.gt_is_negative and (x.pred_down_suspected or x.pred_incident_triggered)
        )
        slices.append(
            BreakdownSlice(
                dimension=dimension,
                value=val,
                clip_count=len(items),
                fall_event=fe,
                fallen_state=fs,
                down_state_persistence_acc=pers,
                false_alarm_incidents=fa_inc,
                false_alarm_suspected=fa_sus,
            )
        )
    return slices


def aggregate_split_metrics(
    split_name: str,
    results: list[ClipEvalResult],
    *,
    dataset_revision: str = OMNIFALL_HF_REVISION,
) -> SplitEvalMetrics:
    """Aggregate clip results into per-split metrics and deployment-dimension breakdowns."""
    domain_map = {
        "of-sta-cs": "staged",
        "of-sta-cv": "staged",
        "of-syn": "synthetic",
        "of-itw": "wild_holdout",
        "scenario_matrix": "synthetic_gap_matrix",
    }
    domain = domain_map.get(split_name, "custom")
    is_holdout = split_name == "of-itw"

    fe_prf = _compute_prf(
        tp=sum(1 for r in results if r.fall_event_tp),
        fp=sum(1 for r in results if r.fall_event_fp),
        fn=sum(1 for r in results if r.fall_event_fn),
    )
    fs_prf = _compute_prf(
        tp=sum(1 for r in results if r.fallen_state_tp),
        fp=sum(1 for r in results if r.fallen_state_fp),
        fn=sum(1 for r in results if r.fallen_state_fn),
    )

    neg_clips = [r for r in results if r.gt_is_negative]
    neg_sec = sum(r.total_evaluated_sec for r in neg_clips)
    fa_inc = sum(1 for r in neg_clips if r.pred_incident_triggered)
    fa_sus = sum(1 for r in neg_clips if r.pred_down_suspected or r.pred_incident_triggered)
    fa_clip_rate = round(fa_inc / len(neg_clips), 4) if neg_clips else 0.0
    neg_days = max(neg_sec / 86_400.0, 1e-6)
    fa_per_day = round(fa_inc / neg_days, 2) if fa_inc > 0 else 0.0
    sus_fa_per_day = round(fa_sus / neg_days, 2) if fa_sus > 0 else 0.0

    fe_lats = [r.fall_event_latency_sec for r in results if r.fall_event_latency_sec is not None]
    ds_lats = [r.down_state_latency_sec for r in results if r.down_state_latency_sec is not None]
    inc_lats = [r.incident_latency_sec for r in results if r.incident_latency_sec is not None]

    tot_eval_frames = sum(r.fallen_eval_frames for r in results)
    tot_active_frames = sum(r.fallen_active_frames for r in results)
    persistence_acc = round(tot_active_frames / tot_eval_frames, 4) if tot_eval_frames > 0 else None

    avg_ms = round(statistics.mean(r.avg_pipeline_ms for r in results), 2) if results else 0.0

    return SplitEvalMetrics(
        split_name=split_name,
        domain=domain,
        is_holdout=is_holdout,
        dataset_revision=dataset_revision,
        clips_evaluated=len(results),
        positive_fall_clips=sum(1 for r in results if r.gt_has_fall),
        positive_fallen_clips=sum(1 for r in results if r.gt_has_fallen),
        negative_clips=len(neg_clips),
        total_negative_duration_sec=round(neg_sec, 2),
        fall_event=fe_prf,
        fallen_state=fs_prf,
        false_alarm_incident_count=fa_inc,
        false_alarm_suspected_count=fa_sus,
        false_alarm_clip_rate=fa_clip_rate,
        estimated_false_alarms_per_day=fa_per_day,
        estimated_suspected_false_alarms_per_day=sus_fa_per_day,
        median_fall_event_latency_sec=round(statistics.median(fe_lats), 2) if fe_lats else None,
        median_down_state_latency_sec=round(statistics.median(ds_lats), 2) if ds_lats else None,
        median_incident_latency_sec=round(statistics.median(inc_lats), 2) if inc_lats else None,
        down_state_persistence_accuracy=persistence_acc,
        total_cluster_resets_during_fallen=sum(r.cluster_resets_during_fallen for r in results),
        avg_pipeline_ms_per_frame=avg_ms,
        video_only_verified=all(r.audio_packets_decoded == 0 for r in results),
        by_viewpoint=_compute_breakdown(results, "viewpoint", "viewpoint"),
        by_room_type=_compute_breakdown(results, "room_type", "room_type"),
        by_age_group=_compute_breakdown(results, "age_group", "age_group"),
        by_fall_direction=_compute_breakdown(results, "fall_direction", "fall_direction"),
        by_occlusion=_compute_breakdown(results, "occlusion", "occlusion"),
        clip_results=results,
    )


def evaluate_omnifall_split(
    omnifall_dir: Path,
    split_name: str,
    engine: DetectorPoseEngine,
    *,
    partition: str = "test",
    max_clips: int = 0,
    target_fps: float = 5.0,
    extend_tail_sec: float = 20.0,
    thresholds: DetectionThresholds | None = None,
    cache_dir: Path | None = None,
    model_cache_key: str = "default",
) -> SplitEvalMetrics:
    """Evaluate all available videos in one OmniFall split through VisionPipeline."""
    clips = load_omnifall_split_clips(
        omnifall_dir,
        split_name,
        partition=partition,
        max_clips=max_clips,
    )
    revision = read_omnifall_revision(omnifall_dir)
    results = [
        evaluate_omnifall_clip(
            clip,
            engine,
            target_fps=target_fps,
            extend_tail_sec=extend_tail_sec,
            thresholds=thresholds,
            cache_dir=cache_dir,
            model_cache_key=model_cache_key,
        )
        for clip in clips
    ]
    return aggregate_split_metrics(split_name, results, dataset_revision=revision)
