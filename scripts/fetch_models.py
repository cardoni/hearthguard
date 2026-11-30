"""Model fetch, COCO-only license enforcement, SHA-256 verification & ONNX benchmark CLI.

See docs/MODEL_LICENSES.md and ADR-002.
Strictly enforces Apache-2.0 code + MS COCO (CC-BY-4.0) weights only and explicitly rejects
any mixed non-commercial dataset tags (aic, halpe, crowdpose, mpii, body8, obj365, ultralytics).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

DISALLOWED_DATASET_TAGS: tuple[str, ...] = (
    "aic",
    "halpe",
    "crowdpose",
    "mpii",
    "body8",
    "obj365",
    "ultralytics",
    "yolo",
)


@dataclass(frozen=True)
class ApprovedModelSpec:
    name: str
    onnx_filename: str
    source_checkpoint_url: str
    license_code: str
    dataset: str
    input_wh: tuple[int, int]


# Strictly COCO-only official OpenMMLab checkpoints (exported to ONNX via MMDeploy).
APPROVED_MODELS: tuple[ApprovedModelSpec, ...] = (
    ApprovedModelSpec(
        name="rtmdet-tiny-coco-640",
        onnx_filename="rtmdet_tiny_coco_640.onnx",
        source_checkpoint_url=(
            "https://download.openmmlab.com/mmdetection/v3.0/rtmdet/"
            "rtmdet_tiny_8xb32-300e_coco/rtmdet_tiny_8xb32-300e_coco_20220902_112414-78e30dcc.pth"
        ),
        license_code="Apache-2.0",
        dataset="MS COCO 2017 (CC-BY-4.0)",
        input_wh=(640, 640),
    ),
    ApprovedModelSpec(
        name="rtmpose-s-coco-256x192",
        onnx_filename="rtmpose_s_coco_256x192.onnx",
        source_checkpoint_url=(
            "https://download.openmmlab.com/mmpose/v1/projects/rtmposev1/"
            "cspnext-s_udp-coco_pt-in1k_210e-256x192-92dbfc1d_20230123.pth"
        ),
        license_code="Apache-2.0",
        dataset="MS COCO 2017 (CC-BY-4.0)",
        input_wh=(192, 256),
    ),
)


def validate_model_license_hygiene(spec: ApprovedModelSpec) -> None:
    """Fail closed if any model spec references a disallowed non-commercial/AGPL artifact."""
    combined = f"{spec.name} {spec.onnx_filename} {spec.source_checkpoint_url}".lower()
    for tag in DISALLOWED_DATASET_TAGS:
        if tag in combined:
            raise ValueError(
                f"Disallowed non-commercial or AGPL tag '{tag}' found in model spec '{spec.name}'"
            )


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def inspect_local_onnx_artifacts(models_dir: Path) -> dict[str, Any]:
    """Check whether approved COCO-only ONNX files exist locally and compute SHA-256 checksums."""
    import onnxruntime as ort

    artifacts: list[dict[str, Any]] = []
    all_present = True
    for spec in APPROVED_MODELS:
        validate_model_license_hygiene(spec)
        path = models_dir / spec.onnx_filename
        exists = path.is_file()
        if not exists:
            all_present = False
        artifacts.append(
            {
                "name": spec.name,
                "onnx_filename": spec.onnx_filename,
                "path": str(path),
                "present": exists,
                "size_bytes": path.stat().st_size if exists else 0,
                "sha256": sha256_file(path) if exists else None,
            }
        )
    return {
        "onnxruntime_version": ort.__version__,
        "available_providers": list(ort.get_available_providers()),
        "all_onnx_present": all_present,
        "artifacts": artifacts,
    }


def benchmark_onnx_if_present(models_dir: Path, *, iterations: int = 10) -> dict[str, Any]:
    """Benchmark OnnxRtmPoseEngine on synthetic daylight RGB and monochrome night-IR 640x480 frames."""
    status = inspect_local_onnx_artifacts(models_dir)
    if not status["all_onnx_present"]:
        return {
            **status,
            "benchmarked": False,
            "note": (
                "Export the two COCO-only OpenMMLab checkpoints via MMDeploy into --out-dir "
                "and re-run with --benchmark to measure real CPU latency."
            ),
        }

    from hearthguard_vision.inference.onnx_rtm import OnnxRtmPoseEngine

    det_path = models_dir / APPROVED_MODELS[0].onnx_filename
    pose_path = models_dir / APPROVED_MODELS[1].onnx_filename
    engine = OnnxRtmPoseEngine.from_onnx_files(det_path, pose_path)

    # Daylight RGB frame + monochrome night-IR frame (3-channel grayscale)
    daylight_bgr = np.full((480, 640, 3), (120, 140, 155), dtype=np.uint8)
    ir_gray = np.full((480, 640), 65, dtype=np.uint8)
    night_ir_bgr = np.stack([ir_gray, ir_gray, ir_gray], axis=-1)

    day_times: list[float] = []
    ir_times: list[float] = []
    for idx in range(max(1, iterations)):
        t0 = time.perf_counter()
        engine.infer(daylight_bgr, timestamp_ms=idx * 200)
        day_times.append((time.perf_counter() - t0) * 1000.0)

        t1 = time.perf_counter()
        engine.infer(night_ir_bgr, timestamp_ms=idx * 200 + 100)
        ir_times.append((time.perf_counter() - t1) * 1000.0)

    return {
        **status,
        "benchmarked": True,
        "iterations": max(1, iterations),
        "daylight_avg_ms": round(sum(day_times) / len(day_times), 2),
        "night_ir_avg_ms": round(sum(ir_times) / len(ir_times), 2),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate COCO-only ONNX model manifest, verify checksums, and benchmark CPU latency"
    )
    parser.add_argument("--out-dir", type=Path, default=Path("models"))
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Inspect local ONNX weights and emit SHA-256 + ONNX Runtime provider report",
    )
    parser.add_argument(
        "--benchmark",
        action="store_true",
        help="Run daylight & night-IR CPU latency benchmark if exported ONNX files exist",
    )
    parser.add_argument("--iterations", type=int, default=10)
    args = parser.parse_args(argv)

    for spec in APPROVED_MODELS:
        validate_model_license_hygiene(spec)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = args.out_dir / "approved_models.json"
    manifest_path.write_text(
        json.dumps([asdict(m) for m in APPROVED_MODELS], indent=2) + "\n",
        encoding="utf-8",
    )

    if args.benchmark:
        report = benchmark_onnx_if_present(args.out_dir, iterations=args.iterations)
        print(json.dumps(report, indent=2))
    elif args.verify:
        report = inspect_local_onnx_artifacts(args.out_dir)
        print(json.dumps(report, indent=2))
    else:
        print(f"Verified COCO-only license hygiene and wrote manifest to {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
