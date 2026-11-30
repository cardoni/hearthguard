"""HearthGuard vision package: ONNX inference, tracking, geometry, and monitoring state machines."""

from hearthguard_vision.features import PostureFeatureExtractor, PostureFeatures
from hearthguard_vision.geometry import (
    GroundPlaneCalibrator,
    ZoneAssessment,
    ZoneClassifier,
    point_in_polygon,
)
from hearthguard_vision.home_coordinator import CaregiverVisitRecord, HomeOccupancyCoordinator
from hearthguard_vision.pipeline import CameraPipelineResult, VisionPipeline
from hearthguard_vision.state_machine import CameraStateMachine
from hearthguard_vision.tracker import (
    DtByteTracker,
    SpatialFloorCluster,
    SpatialFloorClusterTracker,
    StaticFalsePositiveFilter,
)

__all__ = [
    "CameraPipelineResult",
    "CameraStateMachine",
    "CaregiverVisitRecord",
    "DtByteTracker",
    "GroundPlaneCalibrator",
    "HomeOccupancyCoordinator",
    "PostureFeatureExtractor",
    "PostureFeatures",
    "SpatialFloorCluster",
    "SpatialFloorClusterTracker",
    "StaticFalsePositiveFilter",
    "VisionPipeline",
    "ZoneAssessment",
    "ZoneClassifier",
    "point_in_polygon",
]
