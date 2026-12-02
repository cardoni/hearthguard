"""Typed domain schemas for HearthGuard (ADR-001 & ADR-005).

All coordinates for bounding boxes, keypoints, and zones are normalized to [0.0, 1.0]
so zones, ground-plane models, and rules remain resolution-independent across cameras.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

COCO_KEYPOINT_NAMES: tuple[str, ...] = (
    "nose",
    "left_eye",
    "right_eye",
    "left_ear",
    "right_ear",
    "left_shoulder",
    "right_shoulder",
    "left_elbow",
    "right_elbow",
    "left_wrist",
    "right_wrist",
    "left_hip",
    "right_hip",
    "left_knee",
    "right_knee",
    "left_ankle",
    "right_ankle",
)

KP_NOSE = 0
KP_LEFT_EYE = 1
KP_RIGHT_EYE = 2
KP_LEFT_EAR = 3
KP_RIGHT_EAR = 4
KP_LEFT_SHOULDER = 5
KP_RIGHT_SHOULDER = 6
KP_LEFT_ELBOW = 7
KP_RIGHT_ELBOW = 8
KP_LEFT_WRIST = 9
KP_RIGHT_WRIST = 10
KP_LEFT_HIP = 11
KP_RIGHT_HIP = 12
KP_LEFT_KNEE = 13
KP_RIGHT_KNEE = 14
KP_LEFT_ANKLE = 15
KP_RIGHT_ANKLE = 16


class CameraProvider(StrEnum):
    """Supported and planned camera ingest providers (ADR-005)."""

    RING_PARTNER = "ring_partner"
    RING_DEV = "ring_dev"
    LAN_RTSP = "lan_rtsp"
    EDGE_DEVICE = "edge_device"
    REPLAY_FILE = "replay_file"


class PowerSource(StrEnum):
    """Camera power capability determining safe WATCH polling strategy."""

    WIRED = "wired"
    BATTERY = "battery"
    UNKNOWN = "unknown"


class ZoneType(StrEnum):
    """Behavior of a polygon drawn during onboarding.

    ``bed`` and ``couch_chair`` are the only surfaces where lying down is expected.
    ``seating`` names a chair or wheelchair and does not suppress fall detection.
    Doorway values are ankle thresholds, not room categories.
    """

    FLOOR = "floor"
    BED = "bed"
    COUCH_CHAIR = "couch_chair"
    SEATING = "seating"
    EXIT_DOORWAY = "exit_doorway"
    BATHROOM_DOOR = "bathroom_door"
    ENTRY_DOOR = "entry_door"


class CameraState(StrEnum):
    """Per-camera monitoring state machine states."""

    IDLE = "IDLE"
    ACTIVE = "ACTIVE"
    COOLDOWN = "COOLDOWN"
    WATCH = "WATCH"
    DOWN_SUSPECTED = "DOWN_SUSPECTED"
    INCIDENT = "INCIDENT"


class HomeOccupancyState(StrEnum):
    """Home-level occupancy state coordinating across all cameras."""

    HOME_OCCUPIED = "HOME_OCCUPIED"
    AWAY = "AWAY"
    VISIT_ACTIVE = "VISIT_ACTIVE"


class DownTier(StrEnum):
    """Classification of why a down/emergency condition triggered."""

    NONE = "NONE"
    FALL_EVENT = "FALL_EVENT"
    TIER1_OPEN_FLOOR = "TIER1_OPEN_FLOOR"
    TIER2_AMBIGUOUS = "TIER2_AMBIGUOUS"
    BLIND_SPOT_DISAPPEARANCE = "BLIND_SPOT_DISAPPEARANCE"


class TelemetryEventType(StrEnum):
    """Universal edge-to-cloud / vision-to-backend event types (ADR-005)."""

    PERSON_STATE = "person_state"
    ZONE_TRANSITION = "zone_transition"
    FALL_SUSPECTED = "fall_suspected"
    INCIDENT_TRIGGERED = "incident_triggered"
    NEAR_MISS = "near_miss"
    STOOD_BACK_UP = "stood_back_up"
    BLIND_SPOT_DISAPPEARANCE = "blind_spot_disappearance"
    CAMERA_STATE_CHANGED = "camera_state_changed"
    HOME_OCCUPANCY_CHANGED = "home_occupancy_changed"
    AWAY_CHECKIN_DUE = "away_checkin_due"
    BATHROOM_DWELL_ALERT = "bathroom_dwell_alert"
    MOBILITY_SNAPSHOT = "mobility_snapshot"
    HAZARD_DETECTED = "hazard_detected"
    HEARTBEAT = "heartbeat"


class Point2D(BaseModel):
    """Normalized image coordinate in [0.0, 1.0]."""

    model_config = ConfigDict(frozen=True)

    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)


class ZonePolygon(BaseModel):
    """Named polygon region in normalized camera coordinates."""

    model_config = ConfigDict(frozen=True)

    zone_id: str
    name: str
    zone_type: ZoneType
    points: list[Point2D] = Field(min_length=3)


class BoundingBox(BaseModel):
    """Normalized [x1, y1, x2, y2] bounding box."""

    model_config = ConfigDict(frozen=True)

    x1: float = Field(ge=0.0, le=1.0)
    y1: float = Field(ge=0.0, le=1.0)
    x2: float = Field(ge=0.0, le=1.0)
    y2: float = Field(ge=0.0, le=1.0)

    @property
    def width(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(0.0, self.y2 - self.y1)

    @property
    def area(self) -> float:
        return self.width * self.height

    @property
    def aspect_ratio(self) -> float:
        """Width / height ratio (> 1.0 indicates wider than tall, i.e., horizontal)."""
        if self.height <= 1e-6:
            return 0.0
        return self.width / self.height

    @property
    def center(self) -> Point2D:
        return Point2D(
            x=min(1.0, max(0.0, (self.x1 + self.x2) * 0.5)),
            y=min(1.0, max(0.0, (self.y1 + self.y2) * 0.5)),
        )

    @property
    def bottom_center(self) -> Point2D:
        """Ground-contact fallback when ankle keypoints are occluded."""
        return Point2D(
            x=min(1.0, max(0.0, (self.x1 + self.x2) * 0.5)),
            y=min(1.0, max(0.0, self.y2)),
        )


class Keypoint(BaseModel):
    """Single 2D COCO pose keypoint in normalized coordinates."""

    model_config = ConfigDict(frozen=True)

    x: float = Field(ge=0.0, le=1.0)
    y: float = Field(ge=0.0, le=1.0)
    confidence: float = Field(ge=0.0, le=1.0)


class Pose17(BaseModel):
    """17-keypoint COCO human skeleton."""

    model_config = ConfigDict(frozen=True)

    keypoints: tuple[Keypoint, ...]

    @field_validator("keypoints")
    @classmethod
    def _validate_len(cls, value: tuple[Keypoint, ...]) -> tuple[Keypoint, ...]:
        if len(value) != 17:
            raise ValueError(f"Pose17 requires exactly 17 keypoints, got {len(value)}")
        return value

    def _midpoint(
        self, idx_a: int, idx_b: int, min_conf: float = 0.25
    ) -> tuple[Point2D, float] | None:
        kp_a = self.keypoints[idx_a]
        kp_b = self.keypoints[idx_b]
        valid_a = kp_a.confidence >= min_conf
        valid_b = kp_b.confidence >= min_conf
        if valid_a and valid_b:
            return (
                Point2D(x=(kp_a.x + kp_b.x) * 0.5, y=(kp_a.y + kp_b.y) * 0.5),
                (kp_a.confidence + kp_b.confidence) * 0.5,
            )
        if valid_a:
            return Point2D(x=kp_a.x, y=kp_a.y), kp_a.confidence * 0.75
        if valid_b:
            return Point2D(x=kp_b.x, y=kp_b.y), kp_b.confidence * 0.75
        return None

    def shoulder_midpoint(self, min_conf: float = 0.25) -> tuple[Point2D, float] | None:
        return self._midpoint(KP_LEFT_SHOULDER, KP_RIGHT_SHOULDER, min_conf)

    def hip_midpoint(self, min_conf: float = 0.25) -> tuple[Point2D, float] | None:
        return self._midpoint(KP_LEFT_HIP, KP_RIGHT_HIP, min_conf)

    def ankle_midpoint(self, min_conf: float = 0.25) -> tuple[Point2D, float] | None:
        return self._midpoint(KP_LEFT_ANKLE, KP_RIGHT_ANKLE, min_conf)

    def ground_contact_point(self, bbox: BoundingBox, min_conf: float = 0.30) -> Point2D:
        """Perspective-safe ground-contact point: ankles when visible, else bbox bottom-center."""
        ankles = self.ankle_midpoint(min_conf=min_conf)
        if ankles is not None:
            return ankles[0]
        return bbox.bottom_center

    def head_box(self, bbox: BoundingBox, min_conf: float = 0.20) -> BoundingBox:
        """Compute normalized head bounding box for privacy face-blurring."""
        head_pts = [
            self.keypoints[i]
            for i in (KP_NOSE, KP_LEFT_EYE, KP_RIGHT_EYE, KP_LEFT_EAR, KP_RIGHT_EAR)
            if self.keypoints[i].confidence >= min_conf
        ]
        if head_pts:
            xs = [p.x for p in head_pts]
            ys = [p.y for p in head_pts]
            span = max(max(xs) - min(xs), max(ys) - min(ys), min(bbox.width, bbox.height) * 0.28)
            pad = max(span * 1.15, 0.055)
            cx = sum(xs) / len(xs)
            cy = sum(ys) / len(ys)
            return BoundingBox(
                x1=max(0.0, cx - pad),
                y1=max(0.0, cy - pad),
                x2=min(1.0, cx + pad),
                y2=min(1.0, cy + pad),
            )
        # Fallback to upper portion of person bbox when facial keypoints are occluded.
        return BoundingBox(
            x1=bbox.x1,
            y1=bbox.y1,
            x2=bbox.x2,
            y2=min(1.0, bbox.y1 + bbox.height * 0.30),
        )


class ObjectDetection(BaseModel):
    """Raw single-frame detection from Stage-1 detector (+ optional Stage-2 pose)."""

    model_config = ConfigDict(frozen=True)

    class_id: int
    class_name: str
    confidence: float = Field(ge=0.0, le=1.0)
    bbox: BoundingBox
    pose: Pose17 | None = None


class TrackedPerson(BaseModel):
    """Temporally associated person track output by dt-aware ByteTrack."""

    model_config = ConfigDict(frozen=True)

    track_id: int
    bbox: BoundingBox
    confidence: float = Field(ge=0.0, le=1.0)
    pose: Pose17 | None = None
    velocity_x: float = 0.0
    velocity_y: float = 0.0
    age_sec: float = 0.0
    hits: int = 1


class FrameMetadata(BaseModel):
    """Video-only frame metadata contract (CA Penal Code §632: has_audio is strictly False)."""

    model_config = ConfigDict(frozen=True)

    camera_id: str
    home_id: str
    org_id: str = "family_default"
    timestamp_ms: int
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    frame_index: int = Field(ge=0)
    is_ir_night: bool = False
    provider: CameraProvider = CameraProvider.REPLAY_FILE
    has_audio: Literal[False] = False


class MotionTriggerEvent(BaseModel):
    """Normalized motion/webhook trigger from any CameraProvider."""

    model_config = ConfigDict(frozen=True)

    request_id: str = Field(default_factory=lambda: str(uuid4()))
    camera_id: str
    home_id: str
    org_id: str = "family_default"
    timestamp_ms: int
    end_timestamp_ms: int | None = None
    event_id: str | None = None
    sub_type: Literal["human", "motion"] = "human"
    provider: CameraProvider = CameraProvider.RING_PARTNER


class TelemetryEvent(BaseModel):
    """Structured event emitted from VisionPipeline to Backend (ADR-005)."""

    model_config = ConfigDict(frozen=True)

    event_id: str = Field(default_factory=lambda: str(uuid4()))
    org_id: str = "family_default"
    home_id: str
    camera_id: str
    room_name: str
    timestamp_ms: int
    event_type: TelemetryEventType
    camera_state: CameraState
    down_tier: DownTier = DownTier.NONE
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    active_person_count: int = Field(default=0, ge=0)
    track_ids: list[int] = Field(default_factory=list)
    zone_type: ZoneType | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    blurred_frame_b64: str | None = None
    blurred_frames_b64: list[str] = Field(default_factory=list)
