"""Apache-2.0 COCO-only two-stage ONNX Runtime engine: RTMDet-tiny + RTMPose-s (SimCC).

See docs/adr/ADR-002-onnx-rtmdet-rtmpose-bytetrack.md and docs/MODEL_LICENSES.md.
Uses strictly CPUExecutionProvider by default so the same code runs identically on
macOS arm64, Fly.io Linux x86_64/arm64 CPUs, and future edge NPUs.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import cv2
import numpy as np
import onnxruntime as ort
from numpy.typing import NDArray

from hearthguard_core.schemas import BoundingBox, Keypoint, ObjectDetection, Pose17
from hearthguard_vision.inference.base import (
    COCO_CLASS_NAMES,
    COCO_FURNITURE_IDS,
    COCO_PERSON_ID,
    COCO_PET_IDS,
    COCO_TV_ID,
    FrameInferenceResult,
)

# MMDet / RTMDet BGR normalization constants
_RTMDET_MEAN = np.array([103.53, 116.28, 123.675], dtype=np.float32)
_RTMDET_STD = np.array([57.375, 57.12, 58.395], dtype=np.float32)

# MMPose / RTMPose RGB normalization constants
_RTMPOSE_MEAN = np.array([123.675, 116.28, 103.53], dtype=np.float32)
_RTMPOSE_STD = np.array([58.395, 57.12, 57.375], dtype=np.float32)


class OnnxSessionLike(Protocol):
    """Minimal protocol matching onnxruntime.InferenceSession for clean testing."""

    def get_inputs(self) -> list[Any]: ...
    def run(
        self, output_names: list[str] | None, input_feed: dict[str, Any]
    ) -> list[NDArray[np.float32]]: ...


@dataclass(frozen=True)
class LetterboxTransform:
    """Parameters to map letterboxed detector boxes back to original pixel coordinates."""

    scale: float
    pad_x: int
    pad_y: int
    orig_width: int
    orig_height: int


def letterbox_preprocess(
    frame_bgr: NDArray[np.uint8],
    target_wh: tuple[int, int] = (640, 640),
) -> tuple[NDArray[np.float32], LetterboxTransform]:
    """Aspect-preserving letterbox resize + RTMDet BGR normalization into NCHW float32."""
    orig_h, orig_w = frame_bgr.shape[:2]
    target_w, target_h = target_wh
    scale = min(target_w / max(orig_w, 1), target_h / max(orig_h, 1))
    new_w = max(1, round(orig_w * scale))
    new_h = max(1, round(orig_h * scale))

    resized = cv2.resize(frame_bgr, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((target_h, target_w, 3), 114, dtype=np.uint8)
    pad_x = (target_w - new_w) // 2
    pad_y = (target_h - new_h) // 2
    canvas[pad_y : pad_y + new_h, pad_x : pad_x + new_w] = resized

    norm = (canvas.astype(np.float32) - _RTMDET_MEAN) / _RTMDET_STD
    tensor = np.transpose(norm, (2, 0, 1))[np.newaxis, ...]
    return np.ascontiguousarray(tensor, dtype=np.float32), LetterboxTransform(
        scale=scale,
        pad_x=pad_x,
        pad_y=pad_y,
        orig_width=orig_w,
        orig_height=orig_h,
    )


def _nms_numpy(
    boxes: NDArray[np.float32],
    scores: NDArray[np.float32],
    iou_thresh: float = 0.50,
) -> list[int]:
    if boxes.shape[0] == 0:
        return []
    order = np.argsort(scores)[::-1]
    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        yy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        yy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        area_i = max(0.0, float((boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1])))
        area_r = np.maximum(
            0.0, (boxes[rest, 2] - boxes[rest, 0]) * (boxes[rest, 3] - boxes[rest, 1])
        )
        iou = inter / np.maximum(area_i + area_r - inter, 1e-6)
        order = rest[iou <= iou_thresh]
    return keep


def decode_rtmdet_outputs(
    outputs: list[NDArray[np.float32]],
    transform: LetterboxTransform,
    *,
    score_thresh: float = 0.30,
    iou_thresh: float = 0.50,
) -> list[ObjectDetection]:
    """Decode MMDeploy RTMDet ONNX outputs into normalized COCO ObjectDetections.

    Supports both standard MMDeploy output layouts:
      - 2 outputs: `dets` shape [1, N, 5] (`x1, y1, x2, y2, score`) + `labels` shape [1, N]
      - 1 output:  `dets` shape [1, N, 6] or [N, 6] (`x1, y1, x2, y2, score, class_id`)
    """
    if not outputs:
        return []

    if len(outputs) >= 2:
        dets = np.asarray(outputs[0], dtype=np.float32)
        labels = np.asarray(outputs[1], dtype=np.int64)
        if dets.ndim == 3:
            dets = dets[0]
        if labels.ndim == 2:
            labels = labels[0]
        if dets.shape[0] == 0 or dets.shape[1] < 5:
            return []
        raw_boxes = dets[:, :4]
        raw_scores = dets[:, 4]
        raw_classes = labels
    else:
        dets = np.asarray(outputs[0], dtype=np.float32)
        if dets.ndim == 3:
            dets = dets[0]
        if dets.shape[0] == 0 or dets.shape[1] < 6:
            return []
        raw_boxes = dets[:, :4]
        raw_scores = dets[:, 4]
        raw_classes = dets[:, 5].astype(np.int64)

    mask = raw_scores >= score_thresh
    raw_boxes = raw_boxes[mask]
    raw_scores = raw_scores[mask]
    raw_classes = raw_classes[mask]
    if raw_boxes.shape[0] == 0:
        return []

    # Undo letterbox padding & scale into normalized [0, 1] image coordinates
    x1 = np.clip(
        (raw_boxes[:, 0] - transform.pad_x) / transform.scale / transform.orig_width, 0.0, 1.0
    )
    y1 = np.clip(
        (raw_boxes[:, 1] - transform.pad_y) / transform.scale / transform.orig_height, 0.0, 1.0
    )
    x2 = np.clip(
        (raw_boxes[:, 2] - transform.pad_x) / transform.scale / transform.orig_width, 0.0, 1.0
    )
    y2 = np.clip(
        (raw_boxes[:, 3] - transform.pad_y) / transform.scale / transform.orig_height, 0.0, 1.0
    )
    norm_boxes = np.stack([x1, y1, x2, y2], axis=1).astype(np.float32)

    results: list[ObjectDetection] = []
    relevant_classes = {COCO_PERSON_ID, COCO_TV_ID, *COCO_PET_IDS, *COCO_FURNITURE_IDS}
    for cls_id in relevant_classes:
        idx = np.where(raw_classes == cls_id)[0]
        if idx.size == 0:
            continue
        cls_boxes = norm_boxes[idx]
        cls_scores = raw_scores[idx]
        keep = _nms_numpy(cls_boxes, cls_scores, iou_thresh=iou_thresh)
        for k in keep:
            bx1, by1, bx2, by2 = (float(v) for v in cls_boxes[k])
            if bx2 - bx1 <= 1e-4 or by2 - by1 <= 1e-4:
                continue
            results.append(
                ObjectDetection(
                    class_id=cls_id,
                    class_name=COCO_CLASS_NAMES.get(cls_id, f"coco_{cls_id}"),
                    confidence=float(np.clip(cls_scores[k], 0.0, 1.0)),
                    bbox=BoundingBox(x1=bx1, y1=by1, x2=bx2, y2=by2),
                )
            )
    return results


@dataclass(frozen=True)
class PoseCropTransform:
    """Affine crop metadata mapping RTMPose SimCC coordinates back to [0, 1] image coords."""

    center_x_px: float
    center_y_px: float
    scale_w_px: float
    scale_h_px: float
    orig_width: int
    orig_height: int


def crop_person_for_rtmpose(
    frame_bgr: NDArray[np.uint8],
    bbox: BoundingBox,
    *,
    input_wh: tuple[int, int] = (192, 256),
    padding_scale: float = 1.25,
) -> tuple[NDArray[np.float32], PoseCropTransform]:
    """Top-down aspect-preserving person crop & RGB normalization for RTMPose-s (192x256)."""
    orig_h, orig_w = frame_bgr.shape[:2]
    in_w, in_h = input_wh

    bx1 = bbox.x1 * orig_w
    by1 = bbox.y1 * orig_h
    bx2 = bbox.x2 * orig_w
    by2 = bbox.y2 * orig_h
    cx = (bx1 + bx2) * 0.5
    cy = (by1 + by2) * 0.5
    bw = max(2.0, (bx2 - bx1) * padding_scale)
    bh = max(2.0, (by2 - by1) * padding_scale)

    aspect = in_w / in_h
    if bw > bh * aspect:
        bh = bw / aspect
    else:
        bw = bh * aspect

    src = np.array(
        [
            [cx - bw * 0.5, cy - bh * 0.5],
            [cx + bw * 0.5, cy - bh * 0.5],
            [cx - bw * 0.5, cy + bh * 0.5],
        ],
        dtype=np.float32,
    )
    dst = np.array(
        [
            [0.0, 0.0],
            [float(in_w), 0.0],
            [0.0, float(in_h)],
        ],
        dtype=np.float32,
    )
    mat = cv2.getAffineTransform(src, dst)
    cropped_bgr = cv2.warpAffine(frame_bgr, mat, (in_w, in_h), flags=cv2.INTER_LINEAR)
    cropped_rgb = cv2.cvtColor(cropped_bgr, cv2.COLOR_BGR2RGB).astype(np.float32)
    norm = (cropped_rgb - _RTMPOSE_MEAN) / _RTMPOSE_STD
    tensor = np.transpose(norm, (2, 0, 1))[np.newaxis, ...]

    return np.ascontiguousarray(tensor, dtype=np.float32), PoseCropTransform(
        center_x_px=cx,
        center_y_px=cy,
        scale_w_px=bw,
        scale_h_px=bh,
        orig_width=orig_w,
        orig_height=orig_h,
    )


def decode_simcc_outputs(
    simcc_x: NDArray[np.float32],
    simcc_y: NDArray[np.float32],
    crop: PoseCropTransform,
    *,
    input_wh: tuple[int, int] = (192, 256),
    simcc_split_ratio: float = 2.0,
) -> Pose17:
    """Decode RTMPose SimCC 1D logits (`[1, 17, W*2]`, `[1, 17, H*2]`) into normalized Pose17."""
    sx = np.asarray(simcc_x, dtype=np.float32)
    sy = np.asarray(simcc_y, dtype=np.float32)
    if sx.ndim == 3:
        sx = sx[0]
    if sy.ndim == 3:
        sy = sy[0]
    if sx.shape[0] != 17 or sy.shape[0] != 17:
        raise ValueError(
            f"Expected 17 COCO keypoints in SimCC output, got {sx.shape[0]}, {sy.shape[0]}"
        )

    in_w, in_h = input_wh
    x_idx = np.argmax(sx, axis=1)
    y_idx = np.argmax(sy, axis=1)
    x_val = np.max(sx, axis=1)
    y_val = np.max(sy, axis=1)

    # Convert SimCC peak logits/probs into bounded [0, 1] confidence
    raw_score = np.minimum(x_val, y_val)
    if float(np.max(raw_score)) > 1.0 or float(np.min(raw_score)) < 0.0:
        conf = 1.0 / (1.0 + np.exp(-np.clip(raw_score, -20.0, 20.0)))
    else:
        conf = np.clip(raw_score, 0.0, 1.0)

    kps: list[Keypoint] = []
    for k in range(17):
        px_in_crop = float(x_idx[k]) / simcc_split_ratio
        py_in_crop = float(y_idx[k]) / simcc_split_ratio
        px_orig = (crop.center_x_px - crop.scale_w_px * 0.5) + (px_in_crop / in_w) * crop.scale_w_px
        py_orig = (crop.center_y_px - crop.scale_h_px * 0.5) + (py_in_crop / in_h) * crop.scale_h_px
        nx = float(np.clip(px_orig / max(crop.orig_width, 1), 0.0, 1.0))
        ny = float(np.clip(py_orig / max(crop.orig_height, 1), 0.0, 1.0))
        kps.append(Keypoint(x=nx, y=ny, confidence=float(np.clip(conf[k], 0.0, 1.0))))

    return Pose17(keypoints=tuple(kps))


class OnnxRtmPoseEngine:
    """Two-stage CPU ONNX Runtime inference engine: RTMDet-tiny + RTMPose-s."""

    def __init__(
        self,
        *,
        det_session: OnnxSessionLike,
        pose_session: OnnxSessionLike,
        det_input_wh: tuple[int, int] = (640, 640),
        pose_input_wh: tuple[int, int] = (192, 256),
        score_thresh: float = 0.30,
        simcc_split_ratio: float = 2.0,
        model_name: str = "rtmdet-tiny+rtmpose-s-coco-onnx",
    ) -> None:
        self._det_session = det_session
        self._pose_session = pose_session
        self._det_input_name = str(det_session.get_inputs()[0].name)
        self._pose_input_name = str(pose_session.get_inputs()[0].name)
        self._det_wh = det_input_wh
        self._pose_wh = pose_input_wh
        self._score_thresh = score_thresh
        self._simcc_split_ratio = simcc_split_ratio
        self._model_name = model_name

    @classmethod
    def from_onnx_files(
        cls,
        det_model_path: Path,
        pose_model_path: Path,
        *,
        intra_op_threads: int = 2,
        det_input_wh: tuple[int, int] = (640, 640),
        pose_input_wh: tuple[int, int] = (192, 256),
        score_thresh: float = 0.30,
    ) -> OnnxRtmPoseEngine:
        """Load COCO-only ONNX checkpoints with CPUExecutionProvider."""
        if not det_model_path.exists():
            raise FileNotFoundError(
                f"Detector ONNX model not found at {det_model_path}. Run `make fetch-models`."
            )
        if not pose_model_path.exists():
            raise FileNotFoundError(
                f"Pose ONNX model not found at {pose_model_path}. Run `make fetch-models`."
            )
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = intra_op_threads
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

        det_sess = ort.InferenceSession(
            str(det_model_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        pose_sess = ort.InferenceSession(
            str(pose_model_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        return cls(
            det_session=det_sess,
            pose_session=pose_sess,
            det_input_wh=det_input_wh,
            pose_input_wh=pose_input_wh,
            score_thresh=score_thresh,
        )

    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        del timestamp_ms
        t0 = time.perf_counter()

        det_tensor, lb = letterbox_preprocess(frame_bgr, target_wh=self._det_wh)
        det_outputs = self._det_session.run(None, {self._det_input_name: det_tensor})
        detections = decode_rtmdet_outputs(det_outputs, lb, score_thresh=self._score_thresh)

        persons: list[ObjectDetection] = []
        pets: list[ObjectDetection] = []
        furniture: list[ObjectDetection] = []
        tv_boxes: list[BoundingBox] = []

        for det in detections:
            if det.class_id == COCO_PERSON_ID:
                pose_tensor, crop = crop_person_for_rtmpose(
                    frame_bgr, det.bbox, input_wh=self._pose_wh
                )
                pose_outputs = self._pose_session.run(None, {self._pose_input_name: pose_tensor})
                pose = decode_simcc_outputs(
                    pose_outputs[0],
                    pose_outputs[1],
                    crop,
                    input_wh=self._pose_wh,
                    simcc_split_ratio=self._simcc_split_ratio,
                )
                persons.append(det.model_copy(update={"pose": pose}))
            elif det.class_id in COCO_PET_IDS:
                pets.append(det)
            elif det.class_id in COCO_FURNITURE_IDS:
                furniture.append(det)
            elif det.class_id == COCO_TV_ID:
                tv_boxes.append(det.bbox)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return FrameInferenceResult(
            persons=persons,
            pets=pets,
            furniture=furniture,
            tv_boxes=tv_boxes,
            inference_ms=elapsed_ms,
            model_name=self._model_name,
        )
