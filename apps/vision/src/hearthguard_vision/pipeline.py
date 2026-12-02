"""End-to-end VisionPipeline orchestrating detection, tracking, geometry, and state machines.

ADR-005 seam: the exact same VisionPipeline runs in cloud Fly.io containers today and
on LAN bridges / bespoke edge hardware tomorrow, emitting typed TelemetryEvents.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import structlog

from hearthguard_core.config import CameraConfig, HomeConfig
from hearthguard_core.privacy import encode_blurred_jpeg_b64
from hearthguard_core.schemas import TelemetryEvent, TrackedPerson
from hearthguard_ring_client.source import VideoFrame
from hearthguard_vision.features import PostureFeatureExtractor, PostureFeatures
from hearthguard_vision.geometry import GroundPlaneCalibrator, ZoneAssessment, ZoneClassifier
from hearthguard_vision.home_coordinator import HomeOccupancyCoordinator
from hearthguard_vision.inference.base import DetectorPoseEngine, FrameInferenceResult
from hearthguard_vision.inference.vlm import NoOpVlmVerifier, SecondOpinionVerifier
from hearthguard_vision.mobility import PassiveMobilityAnalyzer
from hearthguard_vision.state_machine import CameraStateMachine
from hearthguard_vision.tracker import DtByteTracker, StaticFalsePositiveFilter

logger = structlog.get_logger(__name__)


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

        zones: dict[int, ZoneAssessment] = {}
        features: dict[int, PostureFeatures] = {}
        for tr in tracks:
            # First-pass zone assessment (using bbox aspect as initial horizontal hint)
            prelim_horiz = (
                tr.bbox.aspect_ratio >= runtime.config.thresholds.bbox_horizontal_aspect_ratio
            )
            z = runtime.zone_classifier.classify(tr.bbox, tr.pose, is_horizontal=prelim_horiz)
            feat = runtime.feature_extractor.extract(tr, z, ts_ms)
            # Re-check furniture elevation if pose revealed horizontal collapse despite square bbox
            if feat.is_horizontal_collapsed != prelim_horiz:
                z = runtime.zone_classifier.classify(
                    tr.bbox, tr.pose, is_horizontal=feat.is_horizontal_collapsed
                )
            zones[tr.track_id] = z
            features[tr.track_id] = feat

        runtime.feature_extractor.prune_stale({t.track_id for t in tracks}, ts_ms)

        # Only encode a face-blurred frame when potentially transitioning into suspicion/incident
        need_frame = include_blurred_snapshots and (
            any(f.is_low_or_seated for f in features.values())
            or runtime.state_machine.state.value in ("DOWN_SUSPECTED", "INCIDENT")
        )
        blurred_b64 = (
            encode_blurred_jpeg_b64(
                frame.image_bgr,
                tracks,
                blur_faces=self.home_config.blur_faces_default,
            )
            if need_frame
            else None
        )

        cam_events = runtime.state_machine.step(
            tracks=tracks,
            features_by_track=features,
            zones_by_track=zones,
            timestamp_ms=ts_ms,
            blurred_frame_b64=blurred_b64,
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
