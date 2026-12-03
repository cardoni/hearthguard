"""CLI entry point for `make eval` (Phase 0 ship gates + Scenario Matrix + OmniFall splits)."""

from __future__ import annotations

import argparse
from pathlib import Path

from scripts.fetch_models import APPROVED_MODELS
from scripts.fetch_omnifall import OMNIFALL_HF_REVISION

from eval.harness import run_eval_suite
from eval.omnifall import (
    SplitEvalMetrics,
    evaluate_omnifall_split,
    read_omnifall_revision,
)
from eval.report import render_markdown_report, write_eval_reports
from eval.scenario_matrix import export_synthetic_prompts_manifest, run_scenario_matrix


def _find_onnx_pair(models_dir: Path) -> tuple[Path, Path] | None:
    det_path = models_dir / APPROVED_MODELS[0].onnx_filename
    pose_path = models_dir / APPROVED_MODELS[1].onnx_filename
    if det_path.is_file() and pose_path.is_file():
        return det_path, pose_path
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run HearthGuard deterministic offline evaluation (Phase 0 + Scenario Matrix + OmniFall)"
    )
    parser.add_argument("--out-dir", type=Path, default=Path("eval/reports"))
    parser.add_argument(
        "--omnifall-dir",
        type=Path,
        default=Path("eval/datasets/omnifall"),
        help="Local OmniFall dataset root (gitignored). Skipped automatically if videos/ONNX absent.",
    )
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=Path("models"),
        help="Directory containing exported COCO-only ONNX weights (RTMDet-tiny + RTMPose-s).",
    )
    parser.add_argument(
        "--omnifall-splits",
        default="of-sta-cs,of-sta-cv,of-syn",
        help="Comma-separated OmniFall splits to run (default: of-sta-cs,of-sta-cv,of-syn).",
    )
    parser.add_argument(
        "--include-holdout",
        action="store_true",
        help="Also evaluate OOPS-Fall (of-itw) wild holdout split (use only for final check, never tuning).",
    )
    parser.add_argument(
        "--skip-omnifall",
        action="store_true",
        help="Skip OmniFall video evaluation even if local videos & ONNX weights are present.",
    )
    parser.add_argument(
        "--skip-scenario-matrix",
        action="store_true",
        help="Skip the 36-scenario multi-vantage Scenario Matrix suite.",
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Cap OmniFall evaluation to 8 clips per split for fast smoke runs.",
    )
    parser.add_argument(
        "--max-clips-per-split",
        type=int,
        default=0,
        help="Optional cap on videos evaluated per OmniFall split (0 = all available).",
    )
    parser.add_argument("--target-fps", type=float, default=5.0)
    parser.add_argument(
        "--extend-tail-sec",
        type=float,
        default=20.0,
        help="Uniform long-lie tail extension appended to every OmniFall video clip.",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Disable disk caching of stateless ONNX detector+pose outputs.",
    )
    parser.add_argument(
        "--export-prompts",
        type=Path,
        default=None,
        help="Optional path to export Scenario Matrix structured prompts JSON.",
    )
    args = parser.parse_args(argv)

    if args.export_prompts is not None:
        export_synthetic_prompts_manifest(args.export_prompts)

    summary = run_eval_suite()
    split_metrics: list[SplitEvalMetrics] = []
    omnifall_rev = (
        read_omnifall_revision(args.omnifall_dir)
        if args.omnifall_dir.is_dir()
        else OMNIFALL_HF_REVISION
    )

    if not args.skip_scenario_matrix:
        split_metrics.append(run_scenario_matrix())

    onnx_pair = _find_onnx_pair(args.models_dir)
    if not args.skip_omnifall and args.omnifall_dir.is_dir() and onnx_pair is not None:
        from scripts.fetch_models import sha256_file

        from hearthguard_vision.inference.onnx_rtm import OnnxRtmPoseEngine

        det_path, pose_path = onnx_pair
        engine = OnnxRtmPoseEngine.from_onnx_files(det_path, pose_path)
        cache_dir = None if args.no_cache else (args.omnifall_dir / ".inference_cache")
        model_cache_key = f"{sha256_file(det_path)[:12]}_{sha256_file(pose_path)[:12]}"
        requested_splits = [s.strip() for s in args.omnifall_splits.split(",") if s.strip()]
        if args.include_holdout and "of-itw" not in requested_splits:
            requested_splits.append("of-itw")

        max_clips = 8 if args.smoke else args.max_clips_per_split
        for split_name in requested_splits:
            metrics = evaluate_omnifall_split(
                args.omnifall_dir,
                split_name,
                engine,
                partition="test",
                max_clips=max_clips,
                target_fps=args.target_fps,
                extend_tail_sec=args.extend_tail_sec,
                cache_dir=cache_dir,
                model_cache_key=model_cache_key,
            )
            if metrics.clips_evaluated > 0:
                split_metrics.append(metrics)

    md_path, json_path = write_eval_reports(
        summary,
        args.out_dir,
        split_metrics=split_metrics or None,
        omnifall_revision=omnifall_rev,
    )
    print(
        render_markdown_report(
            summary,
            split_metrics=split_metrics or None,
            omnifall_revision=omnifall_rev,
        )
    )
    print(f"Reports written to:\n  - {md_path}\n  - {json_path}")
    return 0 if summary.all_ship_gates_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
