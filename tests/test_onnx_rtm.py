"""Tests for two-stage ONNX RTMDet-tiny + RTMPose-s SimCC preprocessing, decoding, and runtime."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import onnxruntime as ort
from numpy.typing import NDArray

from hearthguard_core.schemas import BoundingBox
from hearthguard_vision.inference.base import COCO_CAT_ID, COCO_COUCH_ID, COCO_PERSON_ID, COCO_TV_ID
from hearthguard_vision.inference.onnx_rtm import (
    OnnxRtmPoseEngine,
    crop_person_for_rtmpose,
    decode_rtmdet_outputs,
    decode_simcc_outputs,
    letterbox_preprocess,
)


@dataclass
class _FakeInputMeta:
    name: str


class _FakeDetSession:
    def get_inputs(self) -> list[Any]:
        return [_FakeInputMeta(name="input")]

    def run(
        self, output_names: list[str] | None, input_feed: dict[str, Any]
    ) -> list[NDArray[np.float32]]:
        del output_names
        tensor = input_feed["input"]
        assert tensor.shape == (1, 3, 640, 640)
        # Letterbox for 640x480 -> scale=1.0, pad_x=0, pad_y=80
        dets = np.array(
            [
                [
                    [200.0, 180.0, 360.0, 480.0, 0.92],  # person -> orig y=[100, 400]
                    [205.0, 182.0, 358.0, 478.0, 0.70],  # duplicate person (suppressed by NMS)
                    [40.0, 380.0, 140.0, 460.0, 0.85],  # cat
                    [10.0, 260.0, 180.0, 440.0, 0.80],  # couch
                    [450.0, 140.0, 600.0, 300.0, 0.88],  # tv
                ]
            ],
            dtype=np.float32,
        )
        labels = np.array(
            [[COCO_PERSON_ID, COCO_PERSON_ID, COCO_CAT_ID, COCO_COUCH_ID, COCO_TV_ID]],
            dtype=np.float32,
        )
        return [dets, labels]


class _FakePoseSession:
    def get_inputs(self) -> list[Any]:
        return [_FakeInputMeta(name="input")]

    def run(
        self, output_names: list[str] | None, input_feed: dict[str, Any]
    ) -> list[NDArray[np.float32]]:
        del output_names
        tensor = input_feed["input"]
        assert tensor.shape == (1, 3, 256, 192)
        # Put clear SimCC peaks for all 17 keypoints centered in crop (x=96 -> idx 192, y=128 -> idx 256)
        sx = np.full((1, 17, 384), -5.0, dtype=np.float32)
        sy = np.full((1, 17, 512), -5.0, dtype=np.float32)
        for k in range(17):
            sx[0, k, 192] = 4.0
            sy[0, k, 256] = 4.0
        return [sx, sy]


def test_onnxruntime_cpu_provider_available() -> None:
    providers = ort.get_available_providers()
    assert "CPUExecutionProvider" in providers


def test_letterbox_and_rtmdet_simcc_end_to_end() -> None:
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    tensor, lb = letterbox_preprocess(frame, target_wh=(640, 640))
    assert tensor.shape == (1, 3, 640, 640)
    assert lb.pad_x == 0 and lb.pad_y == 80 and lb.scale == 1.0

    # Verify SimCC round-trip accuracy at exact crop center
    box = BoundingBox(x1=0.25, y1=0.20, x2=0.55, y2=0.80)
    pose_tensor, crop = crop_person_for_rtmpose(frame, box, input_wh=(192, 256))
    assert pose_tensor.shape == (1, 3, 256, 192)
    sx = np.full((1, 17, 384), -5.0, dtype=np.float32)
    sy = np.full((1, 17, 512), -5.0, dtype=np.float32)
    sx[:, :, 192] = 5.0
    sy[:, :, 256] = 5.0
    pose = decode_simcc_outputs(sx, sy, crop, input_wh=(192, 256), simcc_split_ratio=2.0)
    assert len(pose.keypoints) == 17
    # Center of box is (0.40, 0.50)
    assert abs(pose.keypoints[0].x - 0.40) < 0.015
    assert abs(pose.keypoints[0].y - 0.50) < 0.015
    assert pose.keypoints[0].confidence > 0.95

    # Full two-stage engine separates persons (with NMS + Pose17), pets, furniture, and TVs
    engine = OnnxRtmPoseEngine(det_session=_FakeDetSession(), pose_session=_FakePoseSession())
    res = engine.infer(frame, timestamp_ms=1000)
    assert len(res.persons) == 1  # duplicate person box suppressed by NMS
    assert res.persons[0].pose is not None
    assert len(res.pets) == 1 and res.pets[0].class_name == "cat"
    assert len(res.furniture) == 1 and res.furniture[0].class_name == "couch"
    assert len(res.tv_boxes) == 1

    # Also test single-tensor [1, N, 6] RTMDet output format
    single = [np.array([[[200.0, 180.0, 360.0, 480.0, 0.91, 0.0]]], dtype=np.float32)]
    decoded_single = decode_rtmdet_outputs(single, lb)
    assert len(decoded_single) == 1 and decoded_single[0].class_name == "person"
