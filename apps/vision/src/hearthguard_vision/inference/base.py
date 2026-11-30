"""Base protocols and COCO class constants for two-stage detection + pose inference."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

import numpy as np
from numpy.typing import NDArray

from hearthguard_core.schemas import BoundingBox, ObjectDetection

# Standard MS COCO 80-class IDs relevant to senior safety (ADR-002)
COCO_PERSON_ID = 0
COCO_CAT_ID = 15
COCO_DOG_ID = 16
COCO_CHAIR_ID = 56
COCO_COUCH_ID = 57
COCO_BED_ID = 59
COCO_TV_ID = 62

COCO_PET_IDS: frozenset[int] = frozenset({COCO_CAT_ID, COCO_DOG_ID})
COCO_FURNITURE_IDS: frozenset[int] = frozenset({COCO_CHAIR_ID, COCO_COUCH_ID, COCO_BED_ID})

COCO_CLASS_NAMES: dict[int, str] = {
    COCO_PERSON_ID: "person",
    COCO_CAT_ID: "cat",
    COCO_DOG_ID: "dog",
    COCO_CHAIR_ID: "chair",
    COCO_COUCH_ID: "couch",
    COCO_BED_ID: "bed",
    COCO_TV_ID: "tv",
}


@dataclass(frozen=True)
class FrameInferenceResult:
    """Structured output of a single frame through Stage-1 detection + Stage-2 pose."""

    persons: list[ObjectDetection] = field(default_factory=list)
    pets: list[ObjectDetection] = field(default_factory=list)
    furniture: list[ObjectDetection] = field(default_factory=list)
    tv_boxes: list[BoundingBox] = field(default_factory=list)
    inference_ms: float = 0.0
    model_name: str = "unknown"


@runtime_checkable
class DetectorPoseEngine(Protocol):
    """Protocol implemented by OnnxRtmPoseEngine and offline deterministic replay engines."""

    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        """Detect people (with 17 COCO keypoints), pets, furniture, and TVs in a BGR frame."""
        ...
