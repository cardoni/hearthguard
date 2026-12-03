"""Markdown and JSON benchmark report generator for `make eval`."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from eval.harness import EvalSummary
from eval.omnifall import BreakdownSlice, SplitEvalMetrics


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{val * 100:.1f}%"


def _fmt_sec(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{val:.2f}s"


def _render_breakdown_table(title: str, slices: Sequence[BreakdownSlice]) -> list[str]:
    if not slices:
        return []
    lines: list[str] = [
        f"#### {title}",
        "",
        "| Slice | Clips | Fall Event (P / R / F1) | Fallen State (P / R / F1) | `DOWN_STATE` Persistence | False Alarms (Inc / Susp) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for s in slices:
        fe = f"{s.fall_event.precision * 100:.0f}% / {s.fall_event.recall * 100:.0f}% / {s.fall_event.f1 * 100:.0f}%"
        fs = f"{s.fallen_state.precision * 100:.0f}% / {s.fallen_state.recall * 100:.0f}% / {s.fallen_state.f1 * 100:.0f}%"
        lines.append(
            f"| `{s.value}` | {s.clip_count} | {fe} | {fs} | "
            f"{_fmt_pct(s.down_state_persistence_acc)} | "
            f"{s.false_alarm_incidents} / {s.false_alarm_suspected} |"
        )
    lines.append("")
    return lines


def _render_split_section(split: SplitEvalMetrics) -> list[str]:
    badge = "WILD HOLDOUT — DO NOT TUNE" if split.is_holdout else split.domain.upper()
    lines: list[str] = [
        f"### Split: `{split.split_name}` ({badge})",
        "",
        f"- **Dataset revision / generator:** `{split.dataset_revision}`",
        f"- **Clips evaluated:** {split.clips_evaluated} "
        f"(fall clips: {split.positive_fall_clips}, fallen clips: {split.positive_fallen_clips}, "
        f"negative clips: {split.negative_clips}, negative duration: {split.total_negative_duration_sec:.1f}s)",
        f"- **Video-only verified (0 audio packets decoded):** `{split.video_only_verified}`",
        f"- **Avg pipeline latency:** `{split.avg_pipeline_ms_per_frame:.2f} ms/frame`",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Fall Event Precision / Recall / F1 | "
        f"{_fmt_pct(split.fall_event.precision)} / {_fmt_pct(split.fall_event.recall)} / {_fmt_pct(split.fall_event.f1)} "
        f"(TP={split.fall_event.tp}, FP={split.fall_event.fp}, FN={split.fall_event.fn}) |",
        f"| Fallen State Precision / Recall / F1 | "
        f"{_fmt_pct(split.fallen_state.precision)} / {_fmt_pct(split.fallen_state.recall)} / {_fmt_pct(split.fallen_state.f1)} "
        f"(TP={split.fallen_state.tp}, FP={split.fallen_state.fp}, FN={split.fallen_state.fn}) |",
        f"| `DOWN_STATE` Persistence Accuracy | {_fmt_pct(split.down_state_persistence_accuracy)} "
        f"(cluster resets={split.total_cluster_resets_during_fallen}) |",
        f"| Negative Clip False-Alarm Rate (Incident) | {_fmt_pct(split.false_alarm_clip_rate)} "
        f"({split.false_alarm_incident_count} inc / {split.false_alarm_suspected_count} susp) |",
        f"| Estimated False Alarms / Day (Incident / Suspected) | "
        f"{split.estimated_false_alarms_per_day:.2f} / {split.estimated_suspected_false_alarms_per_day:.2f} |",
        f"| Median Latency — Fall Event / `DOWN_STATE` / Incident | "
        f"{_fmt_sec(split.median_fall_event_latency_sec)} / "
        f"{_fmt_sec(split.median_down_state_latency_sec)} / "
        f"{_fmt_sec(split.median_incident_latency_sec)} |",
        "",
    ]
    lines.extend(_render_breakdown_table("By Camera Viewpoint / Angle", split.by_viewpoint))
    lines.extend(_render_breakdown_table("By Room / Environment", split.by_room_type))
    lines.extend(_render_breakdown_table("By Subject Age Group", split.by_age_group))
    lines.extend(_render_breakdown_table("By Fall Direction", split.by_fall_direction))
    lines.extend(_render_breakdown_table("By Occlusion vs. Open Floor", split.by_occlusion))
    return lines


def render_markdown_report(
    summary: EvalSummary,
    *,
    split_metrics: Sequence[SplitEvalMetrics] | None = None,
    omnifall_revision: str | None = None,
) -> str:
    """Render a concise, reproducible Markdown evaluation report."""
    status_badge = "PASS" if summary.all_ship_gates_passed else "FAIL"
    lines: list[str] = [
        f"# HearthGuard Offline Evaluation Report ({status_badge})",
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
        "## Phase 0 Per-Scenario Breakdown",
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

    if split_metrics:
        dev_splits = [s for s in split_metrics if not s.is_holdout]
        holdout_splits = [s for s in split_metrics if s.is_holdout]

        lines.extend(
            [
                "",
                "## OmniFall & Multi-Vantage Benchmark Splits",
                "",
            ]
        )
        if omnifall_revision:
            lines.append(f"Pinned OmniFall revision: `simplexsigil2/omnifall@{omnifall_revision}`")
            lines.append("")

        lines.extend(
            [
                "| Split | Domain | Clips | Fall Event F1 | Fallen State F1 | `DOWN_STATE` Persistence | FA / Day (Inc) | Median Fall Lat |",
                "|---|---|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for s in [*dev_splits, *holdout_splits]:
            lines.append(
                f"| `{s.split_name}` | {s.domain} | {s.clips_evaluated} | "
                f"{_fmt_pct(s.fall_event.f1)} | {_fmt_pct(s.fallen_state.f1)} | "
                f"{_fmt_pct(s.down_state_persistence_accuracy)} | "
                f"{s.estimated_false_alarms_per_day:.2f} | "
                f"{_fmt_sec(s.median_fall_event_latency_sec)} |"
            )
        lines.append("")

        for s in dev_splits:
            lines.extend(_render_split_section(s))

        if holdout_splits:
            lines.extend(
                [
                    "## Wild Holdout Evaluation (OOPS-Fall / OF-ItW — Reported Separately)",
                    "",
                    "> **Holdout discipline:** OOPS-Fall (`of-itw`) contains genuine in-the-wild accident clips. "
                    "No thresholds or heuristics are tuned on this split.",
                    "",
                ]
            )
            for s in holdout_splits:
                lines.extend(_render_split_section(s))

    lines.append("")
    lines.append(
        "> **Domain-Gap Caveat:** Staged datasets (OF-Staged) primarily feature young healthy volunteers "
        "in controlled rooms; treat staged recall as an optimistic lower bound on real-world difficulty. "
        "OF-Syn probes elderly demographics and camera viewpoints, and OOPS-Fall (`of-itw`) is the closest "
        "proxy to uncontrolled real-world falls. Evaluation footage is processed strictly video-only "
        "(zero audio decode, CA Penal Code §632) and never shipped in git or build artifacts."
    )
    return "\n".join(lines) + "\n"


def write_eval_reports(
    summary: EvalSummary,
    out_dir: Path,
    *,
    split_metrics: Sequence[SplitEvalMetrics] | None = None,
    omnifall_revision: str | None = None,
) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / "eval_report.md"
    json_path = out_dir / "eval_report.json"

    md_text = render_markdown_report(
        summary,
        split_metrics=split_metrics,
        omnifall_revision=omnifall_revision,
    )
    md_path.write_text(md_text, encoding="utf-8")

    payload: dict[str, object] = dict(summary.to_dict())
    if omnifall_revision:
        payload["omnifall_revision"] = omnifall_revision
    if split_metrics:
        payload["splits"] = {s.split_name: s.to_dict() for s in split_metrics}
    json_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return md_path, json_path
