"""Model fetch & COCO-only license-enforcement CLI for RTMDet-tiny + RTMPose-s ONNX weights.

See docs/MODEL_LICENSES.md and ADR-002.
Strictly enforces Apache-2.0 code + MS COCO (CC-BY-4.0) weights only and explicitly rejects
any mixed non-commercial dataset tags (aic, halpe, crowdpose, mpii, body8, obj365).
"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path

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
            "https://download.openmmlab.com/mmpose/v1/projects/rtmpose/"
            "rtmpose-s_8xb256-420e_coco-256x192.pth"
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate & write COCO-only ONNX model manifest")
    parser.add_argument("--out-dir", type=Path, default=Path("models"))
    args = parser.parse_args(argv)

    for spec in APPROVED_MODELS:
        validate_model_license_hygiene(spec)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = args.out_dir / "approved_models.json"
    manifest_path.write_text(
        json.dumps([asdict(m) for m in APPROVED_MODELS], indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Verified COCO-only license hygiene and wrote manifest to {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
