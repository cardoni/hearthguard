"""HearthGuard vision package: ONNX inference, tracking, geometry, overlays, and workers."""

from hearthguard_vision.features import PostureFeatureExtractor, PostureFeatures
from hearthguard_vision.geometry import (
    GroundPlaneCalibrator,
    ZoneAssessment,
    ZoneClassifier,
    point_in_polygon,
)
from hearthguard_vision.home_coordinator import CaregiverVisitRecord, HomeOccupancyCoordinator
from hearthguard_vision.overlay import encode_overlay_jpeg, render_pose_overlay_bgr
from hearthguard_vision.pipeline import CameraPipelineResult, VisionPipeline
from hearthguard_vision.runtime import MultiHomeVisionRuntime, load_pose_engine_from_env
from hearthguard_vision.state_machine import CameraStateMachine
from hearthguard_vision.tracker import (
    DtByteTracker,
    SpatialFloorCluster,
    SpatialFloorClusterTracker,
    StaticFalsePositiveFilter,
)
from hearthguard_vision.worker import ProcessedJobSummary, VisionQueueWorker

__all__ = [
    "CameraPipelineResult",
    "CameraStateMachine",
    "CaregiverVisitRecord",
    "DtByteTracker",
    "GroundPlaneCalibrator",
    "HomeOccupancyCoordinator",
    "MultiHomeVisionRuntime",
    "PostureFeatureExtractor",
    "PostureFeatures",
    "ProcessedJobSummary",
    "SpatialFloorCluster",
    "SpatialFloorClusterTracker",
    "StaticFalsePositiveFilter",
    "VisionPipeline",
    "VisionQueueWorker",
    "ZoneAssessment",
    "ZoneClassifier",
    "encode_overlay_jpeg",
    "load_pose_engine_from_env",
    "point_in_polygon",
    "render_pose_overlay_bgr",
]
