"""HearthGuard core contracts: schemas, deterministic clocks, config, and privacy helpers."""

from hearthguard_core.clock import Clock, SimulatedClock, SystemClock
from hearthguard_core.config import CameraConfig, DetectionThresholds, HomeConfig
from hearthguard_core.privacy import blur_faces_in_frame, encode_blurred_jpeg_b64
from hearthguard_core.schemas import (
    COCO_KEYPOINT_NAMES,
    BoundingBox,
    CameraProvider,
    CameraState,
    DownTier,
    FrameMetadata,
    HomeOccupancyState,
    Keypoint,
    MotionTriggerEvent,
    ObjectDetection,
    Point2D,
    Pose17,
    PowerSource,
    TelemetryEvent,
    TelemetryEventType,
    TrackedPerson,
    ZonePolygon,
    ZoneType,
)

__all__ = [
    "COCO_KEYPOINT_NAMES",
    "BoundingBox",
    "CameraConfig",
    "CameraProvider",
    "CameraState",
    "Clock",
    "DetectionThresholds",
    "DownTier",
    "FrameMetadata",
    "HomeConfig",
    "HomeOccupancyState",
    "Keypoint",
    "MotionTriggerEvent",
    "ObjectDetection",
    "Point2D",
    "Pose17",
    "PowerSource",
    "SimulatedClock",
    "SystemClock",
    "TelemetryEvent",
    "TelemetryEventType",
    "TrackedPerson",
    "ZonePolygon",
    "ZoneType",
    "blur_faces_in_frame",
    "encode_blurred_jpeg_b64",
]
