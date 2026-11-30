"""CLI entry point for `make eval`."""

from __future__ import annotations

import argparse
from pathlib import Path

from eval.harness import run_eval_suite
from eval.report import render_markdown_report, write_eval_reports


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run HearthGuard deterministic offline evaluation")
    parser.add_argument("--out-dir", type=Path, default=Path("eval/reports"))
    args = parser.parse_args(argv)

    summary = run_eval_suite()
    md_path, json_path = write_eval_reports(summary, args.out_dir)
    print(render_markdown_report(summary))
    print(f"Reports written to:\n  - {md_path}\n  - {json_path}")
    return 0 if summary.all_ship_gates_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
