"""Markdown and JSON benchmark report generator for `make eval`."""

from __future__ import annotations

import json
from pathlib import Path

from eval.harness import EvalSummary


def render_markdown_report(summary: EvalSummary) -> str:
    """Render a concise, reproducible Markdown evaluation report."""
    status_badge = "PASS" if summary.all_ship_gates_passed else "FAIL"
    lines: list[str] = [
        f"# HearthGuard Phase 0 Offline Evaluation Report ({status_badge})",
        "",
        "## MVP Ship-Gate Metrics (§8)",
        "",
        "| Metric | Measured | Target | Gate |",
        "|---|---:|---:|:---:|",
        f"| In-View Fall Recall | {summary.in_view_fall_recall * 100:.1f}% | >= 90.0% | "
        f"{'PASS' if summary.ship_gates['in_view_fall_recall_gte_90pct'] else 'FAIL'} |",
        f"| `DOWN_STATE` >= 60s (Long-Lie) Detection | {summary.long_lie_60s_detection_rate * 100:.1f}% | >= 95.0% | "
        f"{'PASS' if summary.ship_gates['long_lie_60s_detection_gte_95pct'] else 'FAIL'} |",
        f"| Precision | {summary.precision * 100:.1f}% | — | — |",
        f"| Time-to-Alert p50 (incl. Ring pre-roll lag) | {summary.time_to_alert_p50_sec:.2f}s | — | — |",
        f"| Time-to-Alert p95 (incl. Ring pre-roll lag) | {summary.time_to_alert_p95_sec:.2f}s | <= 60.0s | "
        f"{'PASS' if summary.ship_gates['time_to_alert_p95_lte_60s'] else 'FAIL'} |",
        f"| False Alerts / Home-Week | {summary.false_alerts_per_home_week:.2f} ({summary.false_alerts_total} raw FP) | <= 1.0 | "
        f"{'PASS' if summary.ship_gates['false_alerts_per_home_week_lte_1'] else 'FAIL'} |",
        f"| Projected Compute Cost (Fly.io CPU, 5 fps) | ${summary.projected_compute_usd_per_home_month:.3f}/home/mo "
        f"({summary.projected_onnx_ms_per_frame:.1f} ms/frame est.) | < $3.00/home/mo | "
        f"{'PASS' if summary.ship_gates['projected_compute_lt_3usd_home_mo'] else 'FAIL'} |",
        "",
        f"Measured non-ONNX pipeline overhead (tracking + geometry + state machine + face-blur): "
        f"`{summary.pipeline_overhead_ms_per_frame:.3f} ms/frame`.",
        "",
        "## Per-Scenario Breakdown",
        "",
        "| Scenario | Category | Expected | Detected | Tier | Time-to-Alert | Result |",
        "|---|---|---:|---:|---|---:|:---:|",
    ]

    for o in summary.outcomes:
        tta = f"{o.time_to_alert_sec:.1f}s" if o.time_to_alert_sec is not None else "—"
        tier = o.incident_tier or "—"
        lines.append(
            f"| `{o.scenario_id}` | {o.category} | {'INCIDENT' if o.expected_incident else 'SAFE'} | "
            f"{'INCIDENT' if o.detected_incident else 'SAFE'} | `{tier}` | {tta} | "
            f"{'PASS' if o.passed else 'FAIL'} |"
        )

    lines.append("")
    lines.append(
        "> Note: Phase 0 baseline uses deterministic synthetic pose/geometry scenarios (Apache-2.0). "
        "Add real ONNX weights (`make fetch-models`) and staged Ring clips in Phase 1 to validate "
        "visual detector recall on live room geometry and IR night optics."
    )
    return "\n".join(lines) + "\n"


def write_eval_reports(summary: EvalSummary, out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / "eval_report.md"
    json_path = out_dir / "eval_report.json"
    md_path.write_text(render_markdown_report(summary), encoding="utf-8")
    json_path.write_text(json.dumps(summary.to_dict(), indent=2) + "\n", encoding="utf-8")
    return md_path, json_path
