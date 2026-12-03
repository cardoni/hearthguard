"""End-to-end VisionPipeline orchestrating detection, tracking, geometry, and state machines.

ADR-005 seam: the exact same VisionPipeline runs in cloud Fly.io containers today and
on LAN bridges / bespoke edge hardware tomorrow, emitting typed TelemetryEvents.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace

import structlog

from hearthguard_core.config import CameraConfig, HomeConfig
from hearthguard_core.privacy import encode_blurred_jpeg_b64
from hearthguard_core.schemas import (
    BoundingBox,
    ObjectDetection,
    Point2D,
    TelemetryEvent,
    TrackedPerson,
    ZonePolygon,
    ZoneType,
)
from hearthguard_ring_client.source import VideoFrame
from hearthguard_vision.features import PostureFeatureExtractor, PostureFeatures
from hearthguard_vision.geometry import GroundPlaneCalibrator, ZoneAssessment, ZoneClassifier
from hearthguard_vision.home_coordinator import HomeOccupancyCoordinator
from hearthguard_vision.inference.base import (
    COCO_BED_ID,
    COCO_COUCH_ID,
    DetectorPoseEngine,
    FrameInferenceResult,
)
from hearthguard_vision.inference.vlm import NoOpVlmVerifier, SecondOpinionVerifier
from hearthguard_vision.mobility import PassiveMobilityAnalyzer
from hearthguard_vision.state_machine import CameraStateMachine
from hearthguard_vision.tracker import DtByteTracker, StaticFalsePositiveFilter, compute_iou

logger = structlog.get_logger(__name__)

_AUTO_FURNITURE_MIN_CONF = 0.50
_AUTO_FURNITURE_MIN_HITS = 3
_AUTO_FURNITURE_MAX_AREA = 0.45
_AUTO_FURNITURE_MAX_Y2 = 0.96
_AUTO_FURNITURE_TTL_MS = 5_000


@dataclass
class _DetectedFurnitureSlot:
    bbox: BoundingBox
    zone: ZonePolygon
    last_seen_ms: int
    hits: int = 1


@dataclass
class CameraRuntime:
    """Per-camera stateful processing components."""

    config: CameraConfig
    calibrator: GroundPlaneCalibrator
    zone_classifier: ZoneClassifier
    tracker: DtByteTracker
    static_filter: StaticFalsePositiveFilter
    feature_extractor: PostureFeatureExtractor
    state_machine: CameraStateMachine
    mobility_analyzer: PassiveMobilityAnalyzer
    pre_event_frames: deque[tuple[str, dict[str, object]]] = field(
        default_factory=lambda: deque(maxlen=6)
    )
    last_pre_event_capture_ms: int = 0
    auto_furniture_slots: list[_DetectedFurnitureSlot] = field(default_factory=list)


@dataclass(frozen=True)
class CameraPipelineResult:
    """Output produced for each processed video frame."""

    camera_id: str
    timestamp_ms: int
    inference: FrameInferenceResult
    tracks: list[TrackedPerson] = field(default_factory=list)
    features: dict[int, PostureFeatures] = field(default_factory=dict)
    zones: dict[int, ZoneAssessment] = field(default_factory=dict)
    events: list[TelemetryEvent] = field(default_factory=list)


class VisionPipeline:
    """Multi-camera home vision pipeline producing ADR-005 TelemetryEvents."""

    def __init__(
        self,
        home_config: HomeConfig,
        engine: DetectorPoseEngine,
        *,
        vlm_verifier: SecondOpinionVerifier | None = None,
    ) -> None:
        self.home_config = home_config
        self._engine = engine
        self._vlm = vlm_verifier or NoOpVlmVerifier()
        self.coordinator = HomeOccupancyCoordinator(home_config)
        self.cameras: dict[str, CameraRuntime] = {}

        for cam_cfg in home_config.cameras:
            self.register_camera(cam_cfg)

    def register_camera(self, cam_cfg: CameraConfig) -> CameraRuntime:
        calibrator = GroundPlaneCalibrator()
        zone_classifier = ZoneClassifier(cam_cfg.zones, calibrator)
        tracker = DtByteTracker(low_conf_thresh=cam_cfg.thresholds.min_person_confidence * 0.6)
        static_filter = StaticFalsePositiveFilter(
            reject_sec=cam_cfg.thresholds.static_person_reject_sec,
            max_jitter=cam_cfg.thresholds.static_person_max_jitter,
        )
        feature_extractor = PostureFeatureExtractor(calibrator, cam_cfg.thresholds)
        state_machine = CameraStateMachine(cam_cfg, vlm_verifier=self._vlm)
        mobility_analyzer = PassiveMobilityAnalyzer(cam_cfg, calibrator)
        runtime = CameraRuntime(
            config=cam_cfg,
            calibrator=calibrator,
            zone_classifier=zone_classifier,
            tracker=tracker,
            static_filter=static_filter,
            feature_extractor=feature_extractor,
            state_machine=state_machine,
            mobility_analyzer=mobility_analyzer,
        )
        self.cameras[cam_cfg.camera_id] = runtime
        return runtime

    def flush_mobility(self, timestamp_ms: int) -> list[TelemetryEvent]:
        """Flush any accumulated passive mobility snapshots across all registered cameras."""
        flushed: list[TelemetryEvent] = []
        for rt in self.cameras.values():
            ev = rt.mobility_analyzer.flush(
                camera_state=rt.state_machine.state,
                timestamp_ms=timestamp_ms,
            )
            if ev is not None:
                flushed.append(ev)
        return flushed

    @staticmethod
    def _update_auto_furniture(
        runtime: CameraRuntime,
        furniture_dets: list[ObjectDetection],
        timestamp_ms: int,
    ) -> list[ZonePolygon]:
        """Maintain high-confidence persistent COCO resting surfaces (`bed` and `couch` only).

        Conservative safety guardrails prevent noisy floor-mat/blanket detections from ever
        masking a fallen person: requires conf >= 0.50, >= 3 persistent frames, non-floor-spanning
        area (<= 0.45), and bottom edge above the image floor margin (y2 < 0.96).
        """
        runtime.auto_furniture_slots = [
            slot
            for slot in runtime.auto_furniture_slots
            if (timestamp_ms - slot.last_seen_ms) <= _AUTO_FURNITURE_TTL_MS
        ]
        for det in furniture_dets:
            if det.class_id not in (COCO_BED_ID, COCO_COUCH_ID):
                continue
            if det.confidence < _AUTO_FURNITURE_MIN_CONF:
                continue
            b = det.bbox
            if b.area > _AUTO_FURNITURE_MAX_AREA or b.y2 >= _AUTO_FURNITURE_MAX_Y2:
                continue
            ztype = ZoneType.BED if det.class_id == COCO_BED_ID else ZoneType.COUCH_CHAIR
            poly = ZonePolygon(
                zone_id=f"auto_{ztype.value}_{len(runtime.auto_furniture_slots)}",
                name=f"Auto {det.class_name}",
                zone_type=ztype,
                points=[
                    Point2D(x=b.x1, y=b.y1),
                    Point2D(x=b.x2, y=b.y1),
                    Point2D(x=b.x2, y=b.y2),
                    Point2D(x=b.x1, y=b.y2),
                ],
            )
            matched = False
            for slot in runtime.auto_furniture_slots:
                if slot.zone.zone_type == ztype and compute_iou(slot.bbox, b) >= 0.40:
                    slot.bbox = b
                    slot.zone = poly
                    slot.last_seen_ms = timestamp_ms
                    slot.hits += 1
                    matched = True
                    break
            if not matched:
                runtime.auto_furniture_slots.append(
                    _DetectedFurnitureSlot(bbox=b, zone=poly, last_seen_ms=timestamp_ms, hits=1)
                )
        return [
            slot.zone
            for slot in runtime.auto_furniture_slots
            if slot.hits >= _AUTO_FURNITURE_MIN_HITS
        ]

    def process_frame(
        self,
        frame: VideoFrame,
        *,
        from_watch_poll: bool = False,
        include_blurred_snapshots: bool = True,
    ) -> CameraPipelineResult:
        """Run detection, pose, tracking, zone classification, and state machines on one frame."""
        cam_id = frame.metadata.camera_id
        ts_ms = frame.metadata.timestamp_ms
        runtime = self.cameras.get(cam_id)
        if runtime is None:
            raise KeyError(f"Camera '{cam_id}' is not registered in VisionPipeline")

        inference = self._engine.infer(frame.image_bgr, ts_ms)
        min_conf = runtime.config.thresholds.min_person_confidence
        filtered_persons = [p for p in inference.persons if p.confidence >= min_conf * 0.6]

        raw_tracks = runtime.tracker.update(filtered_persons, ts_ms)
        tracks = runtime.static_filter.filter_tracks(raw_tracks, inference.tv_boxes, ts_ms)
        auto_furniture = self._update_auto_furniture(runtime, inference.furniture, ts_ms)

        zones: dict[int, ZoneAssessment] = {}
        features: dict[int, PostureFeatures] = {}
        for tr in tracks:
            # First-pass zone assessment (using bbox aspect as initial horizontal hint)
            prelim_horiz = (
                tr.bbox.aspect_ratio >= runtime.config.thresholds.bbox_horizontal_aspect_ratio
            )
            z = runtime.zone_classifier.classify(
                tr.bbox,
                tr.pose,
                is_horizontal=prelim_horiz,
                extra_furniture_zones=auto_furniture,
            )
            feat = runtime.feature_extractor.extract(tr, z, ts_ms)
            # Re-check furniture elevation if pose revealed horizontal collapse despite square bbox
            if feat.is_horizontal_collapsed != prelim_horiz:
                z = runtime.zone_classifier.classify(
                    tr.bbox,
                    tr.pose,
                    is_horizontal=feat.is_horizontal_collapsed,
                    extra_furniture_zones=auto_furniture,
                )
                if z.on_elevated_furniture and feat.is_rapid_fall_event:
                    feat = replace(feat, is_rapid_fall_event=False)
            zones[tr.track_id] = z
            features[tr.track_id] = feat

        runtime.feature_extractor.prune_stale({t.track_id for t in tracks}, ts_ms)

        # Encode a face-blurred frame during suspicion/incident OR throttled (400ms) into the
        # in-memory pre-event ring buffer while a person is tracked (never persisted unless incident fires).
        is_suspected_or_incident = runtime.state_machine.state.value in (
            "DOWN_SUSPECTED",
            "INCIDENT",
        )
        need_incident_frame = include_blurred_snapshots and (
            any(f.is_low_or_seated for f in features.values()) or is_suspected_or_incident
        )
        need_pre_event_frame = (
            include_blurred_snapshots
            and bool(tracks)
            and not is_suspected_or_incident
            and (ts_ms - runtime.last_pre_event_capture_ms) >= 400
        )
        blurred_b64: str | None = None
        blurred_meta: dict[str, object] | None = None
        if need_incident_frame or need_pre_event_frame:
            blurred_b64 = encode_blurred_jpeg_b64(
                frame.image_bgr,
                tracks,
                blur_faces=self.home_config.blur_faces_default,
            )
            primary_track = tracks[0] if tracks else None
            primary_feat = features.get(primary_track.track_id) if primary_track else None
            blurred_meta = {
                "timestamp_ms": ts_ms,
                "camera_state": runtime.state_machine.state.value,
                "person_count": len(tracks),
                "phase": "before_alert",
                "caption": (
                    f"Person detected in {runtime.config.room_name}"
                    if tracks
                    else f"Monitoring {runtime.config.room_name}"
                ),
            }
            if primary_track is not None:
                blurred_meta["bbox"] = {
                    "x1": round(primary_track.bbox.x1, 4),
                    "y1": round(primary_track.bbox.y1, 4),
                    "x2": round(primary_track.bbox.x2, 4),
                    "y2": round(primary_track.bbox.y2, 4),
                }
            if primary_feat is not None:
                blurred_meta["torso_angle_deg"] = round(primary_feat.torso_angle_deg, 1)
                if primary_feat.is_clearly_upright:
                    blurred_meta["caption"] = f"Upright activity in {runtime.config.room_name}"
                elif primary_feat.is_low_or_seated:
                    blurred_meta["caption"] = (
                        f"Low posture in {runtime.config.room_name} "
                        f"(torso {round(primary_feat.torso_angle_deg)} deg)"
                    )

        pre_event_snapshot = list(runtime.pre_event_frames) if need_incident_frame else None
        if need_pre_event_frame and blurred_b64 is not None and blurred_meta is not None:
            runtime.pre_event_frames.append((blurred_b64, dict(blurred_meta)))
            runtime.last_pre_event_capture_ms = ts_ms

        cam_events = runtime.state_machine.step(
            tracks=tracks,
            features_by_track=features,
            zones_by_track=zones,
            timestamp_ms=ts_ms,
            blurred_frame_b64=blurred_b64 if need_incident_frame else None,
            blurred_frame_meta=blurred_meta if need_incident_frame else None,
            pre_event_frames=pre_event_snapshot,
            from_watch_poll=from_watch_poll,
        )

        # CPU-only passive mobility & stability metrics (zero extra model inference)
        mobility_events = runtime.mobility_analyzer.step(
            tracks=tracks,
            features_by_track=features,
            zones_by_track=zones,
            camera_state=runtime.state_machine.state,
            timestamp_ms=ts_ms,
        )

        # Cross-camera handoff: if resident is active here, notify other cameras in WATCH
        if tracks:
            for other_id, other_rt in self.cameras.items():
                if other_id != cam_id:
                    cam_events.extend(other_rt.state_machine.on_person_seen_elsewhere(ts_ms))

        home_events = self.coordinator.ingest_camera_observation(
            camera_id=cam_id,
            room_name=runtime.config.room_name,
            active_person_count=len(tracks),
            camera_events=cam_events,
            timestamp_ms=ts_ms,
        )

        return CameraPipelineResult(
            camera_id=cam_id,
            timestamp_ms=ts_ms,
            inference=inference,
            tracks=tracks,
            features=features,
            zones=zones,
            events=[*cam_events, *mobility_events, *home_events],
        )


def _worker_entrypoint() -> None:
    """Long-lived container entrypoint for Fly.io vision worker (`MultiHomeVisionRuntime`)."""
    from hearthguard_vision.runtime import run_daemon_from_env

    run_daemon_from_env()


if __name__ == "__main__":
    _worker_entrypoint()
