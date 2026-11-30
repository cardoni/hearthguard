"""End-to-end deterministic offline replay evaluation & §8 MVP ship-gate verification."""

from __future__ import annotations

from pathlib import Path

from eval.harness import run_eval_suite
from eval.report import render_markdown_report, write_eval_reports


def test_full_phase0_eval_suite_meets_all_ship_gates(tmp_path: Path) -> None:
    summary = run_eval_suite()

    assert summary.total_scenarios == 14
    failed = [o.scenario_id for o in summary.outcomes if not o.passed]
    assert not failed, f"Failed eval scenarios: {failed}"

    assert summary.in_view_fall_recall >= 0.90
    assert summary.long_lie_60s_detection_rate >= 0.95
    assert summary.time_to_alert_p95_sec <= 60.0
    assert summary.false_alerts_total == 0
    assert summary.false_alerts_per_home_week <= 1.0
    assert summary.projected_compute_usd_per_home_month < 3.0
    assert summary.all_ship_gates_passed

    md_path, json_path = write_eval_reports(summary, tmp_path)
    assert md_path.exists() and json_path.exists()
    md_text = render_markdown_report(summary)
    assert "PASS" in md_text
    assert "Time-to-Alert p95" in md_text
