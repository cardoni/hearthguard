"""Inference engines and optional face-blurred VLM second opinion."""

from hearthguard_vision.inference.base import (
    COCO_CLASS_NAMES,
    COCO_FURNITURE_IDS,
    COCO_PERSON_ID,
    COCO_PET_IDS,
    COCO_TV_ID,
    DetectorPoseEngine,
    FrameInferenceResult,
)
from hearthguard_vision.inference.onnx_rtm import (
    OnnxRtmPoseEngine,
    crop_person_for_rtmpose,
    decode_rtmdet_outputs,
    decode_simcc_outputs,
    letterbox_preprocess,
)
from hearthguard_vision.inference.vlm import (
    BudgetedVlmVerifier,
    NoOpVlmVerifier,
    SecondOpinionVerifier,
    VlmVerdict,
)

__all__ = [
    "COCO_CLASS_NAMES",
    "COCO_FURNITURE_IDS",
    "COCO_PERSON_ID",
    "COCO_PET_IDS",
    "COCO_TV_ID",
    "BudgetedVlmVerifier",
    "DetectorPoseEngine",
    "FrameInferenceResult",
    "NoOpVlmVerifier",
    "OnnxRtmPoseEngine",
    "SecondOpinionVerifier",
    "VlmVerdict",
    "crop_person_for_rtmpose",
    "decode_rtmdet_outputs",
    "decode_simcc_outputs",
    "letterbox_preprocess",
]
