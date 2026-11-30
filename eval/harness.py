"""Deterministic-clock offline replay harness computing §8 MVP ship-gate metrics."""

from __future__ import annotations

import statistics
import time
from dataclasses import asdict, dataclass, field

import numpy as np
from numpy.typing import NDArray

from eval.synthetic_scenarios import FrameScriptFn, SyntheticScenario, build_standard_scenarios
from hearthguard_core.clock import SimulatedClock
from hearthguard_core.schemas import (
    CameraProvider,
    FrameMetadata,
    TelemetryEvent,
    TelemetryEventType,
)
from hearthguard_ring_client.source import VideoFrame
from hearthguard_vision.inference.base import FrameInferenceResult
from hearthguard_vision.pipeline import VisionPipeline


class _ScriptedReplayEngine:
    """Feeds deterministic scripted frame detections into the production VisionPipeline."""

    def __init__(self, script: FrameScriptFn, start_ms: int) -> None:
        self._script = script
        self._start_ms = start_ms

    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        del frame_bgr
        t_sec = max(0.0, (timestamp_ms - self._start_ms) / 1000.0)
        return self._script(t_sec)


@dataclass(frozen=True)
class ScenarioOutcome:
    scenario_id: str
    category: str
    description: str
    expected_incident: bool
    detected_incident: bool
    passed: bool
    incident_tier: str | None
    time_to_alert_sec: float | None
    near_miss_count: int
    total_frames: int
    pipeline_cpu_ms_per_frame: float
    is_in_view_fall: bool
    is_long_lie_60s: bool


@dataclass(frozen=True)
class EvalSummary:
    total_scenarios: int
    passed_scenarios: int
    in_view_fall_recall: float
    long_lie_60s_detection_rate: float
    precision: float
    time_to_alert_p50_sec: float
    time_to_alert_p95_sec: float
    false_alerts_total: int
    false_alerts_per_home_week: float
    pipeline_overhead_ms_per_frame: float
    projected_onnx_ms_per_frame: float
    projected_compute_usd_per_home_month: float
    ship_gates: dict[str, bool]
    all_ship_gates_passed: bool
    outcomes: list[ScenarioOutcome] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def project_monthly_compute_usd(
    *,
    ms_per_frame_cpu: float = 35.0,
    active_fps: float = 5.0,
    cameras_per_home: int = 3,
    active_minutes_per_camera_day: float = 60.0,
    watch_snapshots_per_camera_day: float = 120.0,
    vcpu_month_usd: float = 12.00,
    ram_and_headroom_multiplier: float = 1.80,
) -> float:
    """Conservative unit-economics model for a 3-camera home on Fly.io shared CPU.

    Assumes two-stage ONNX RTMDet-tiny (~12ms) + RTMPose-s (~18ms) + PyAV/tracker overhead (~5ms)
    = ~35ms CPU/frame across 3 cameras (180 active stream-min/day + 360 WATCH snapshots/day),
    priced with RAM & burst headroom at $12/vCPU-mo equivalent * 1.8x overhead.
    """
    frames_per_day = cameras_per_home * (
        (active_minutes_per_camera_day * 60.0 * active_fps) + watch_snapshots_per_camera_day
    )
    cpu_sec_per_day = frames_per_day * (ms_per_frame_cpu / 1000.0)
    avg_vcpu_fraction = (cpu_sec_per_day / 86_400.0) * ram_and_headroom_multiplier
    return round(avg_vcpu_fraction * vcpu_month_usd, 3)


def run_scenario(scenario: SyntheticScenario) -> ScenarioOutcome:
    """Execute one scenario deterministically through the full production VisionPipeline."""
    spec = scenario.spec
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    start_ms = clock.now_ms()
    cam_cfg = scenario.home_config.cameras[0]

    engine = _ScriptedReplayEngine(scenario.frame_script, start_ms=start_ms)
    pipeline = VisionPipeline(scenario.home_config, engine)
    sm = pipeline.cameras[cam_cfg.camera_id].state_machine

    # Minimal dummy BGR buffer (64x64) so face-blurring & JPEG encoding run for real with tiny CPU
    dummy_bgr: NDArray[np.uint8] = np.full(
        (64, 64, 3), 40 if spec.is_ir_night else 90, dtype=np.uint8
    )

    dt_sec = 1.0 / spec.fps
    total_steps = round(spec.duration_sec * spec.fps)
    all_events: list[TelemetryEvent] = []
    frame_times_ms: list[float] = []
    frames_processed = 0
    watch_switched = False

    # Initial human motion webhook wakes camera from IDLE -> ACTIVE
    all_events.extend(sm.on_motion_trigger(clock.now_ms(), "human"))

    for step_idx in range(total_steps):
        ts_ms = clock.now_ms()
        elapsed_sec = (ts_ms - start_ms) / 1000.0

        # For WATCH-mode long-lie scenario: simulate Ring stream hitting session limit at t=9s
        if spec.use_watch_polling and not watch_switched and elapsed_sec >= 9.0:
            watch_switched = True
            all_events.extend(sm.on_stream_limit_reached(ts_ms))

        from_watch = False
        if sm.state.value == "WATCH":
            if not sm.should_poll_watch(ts_ms):
                clock.advance(dt_sec)
                continue
            from_watch = True

        vf = VideoFrame(
            image_bgr=dummy_bgr,
            metadata=FrameMetadata(
                camera_id=cam_cfg.camera_id,
                home_id=cam_cfg.home_id,
                org_id=cam_cfg.org_id,
                timestamp_ms=ts_ms,
                width=64,
                height=64,
                frame_index=step_idx,
                is_ir_night=spec.is_ir_night,
                provider=CameraProvider.REPLAY_FILE,
                has_audio=False,
            ),
        )
        t0 = time.perf_counter()
        res = pipeline.process_frame(
            vf,
            from_watch_poll=from_watch,
            include_blurred_snapshots=True,
        )
        frame_times_ms.append((time.perf_counter() - t0) * 1000.0)
        frames_processed += 1
        all_events.extend(res.events)
        clock.advance(dt_sec)

    incidents = [e for e in all_events if e.event_type == TelemetryEventType.INCIDENT_TRIGGERED]
    near_misses = [e for e in all_events if e.event_type == TelemetryEventType.NEAR_MISS]
    detected = len(incidents) > 0

    tta_sec: float | None = None
    tier_str: str | None = None
    if detected:
        first_inc = incidents[0]
        tier_str = first_inc.down_tier.value
        onset_ms = start_ms + round((spec.fall_onset_sec or 0.0) * 1000)
        tta_sec = round(
            max(0.0, (first_inc.timestamp_ms - onset_ms) / 1000.0) + spec.simulated_preroll_lag_sec,
            2,
        )

    passed = detected == spec.expected_incident
    if spec.expected_incident and tta_sec is not None and not spec.use_watch_polling:
        # In-view live incidents must meet <= 60s latency target
        passed = passed and (tta_sec <= 60.0)

    return ScenarioOutcome(
        scenario_id=spec.scenario_id,
        category=spec.category,
        description=spec.description,
        expected_incident=spec.expected_incident,
        detected_incident=detected,
        passed=passed,
        incident_tier=tier_str,
        time_to_alert_sec=tta_sec,
        near_miss_count=len(near_misses),
        total_frames=frames_processed,
        pipeline_cpu_ms_per_frame=round(statistics.mean(frame_times_ms), 3)
        if frame_times_ms
        else 0.0,
        is_in_view_fall=spec.is_in_view_fall,
        is_long_lie_60s=spec.is_long_lie_60s,
    )


def run_eval_suite(scenarios: list[SyntheticScenario] | None = None) -> EvalSummary:
    """Run all evaluation scenarios and compute MVP ship-gate metrics."""
    suite = scenarios if scenarios is not None else build_standard_scenarios()
    outcomes = [run_scenario(sc) for sc in suite]

    tp = sum(1 for o in outcomes if o.expected_incident and o.detected_incident)
    fp = sum(1 for o in outcomes if not o.expected_incident and o.detected_incident)

    in_view = [o for o in outcomes if o.is_in_view_fall]
    in_view_recall = (
        sum(1 for o in in_view if o.detected_incident) / len(in_view) if in_view else 1.0
    )

    long_lies = [o for o in outcomes if o.is_long_lie_60s]
    long_lie_rate = (
        sum(1 for o in long_lies if o.detected_incident) / len(long_lies) if long_lies else 1.0
    )

    precision = tp / (tp + fp) if (tp + fp) > 0 else 1.0

    # Time-to-alert p50/p95 across in-view detected falls (includes simulated Ring pre-roll lag)
    in_view_ttas = sorted(
        o.time_to_alert_sec
        for o in outcomes
        if o.is_in_view_fall and o.detected_incident and o.time_to_alert_sec is not None
    )
    if in_view_ttas:
        p50 = float(np.percentile(in_view_ttas, 50))
        p95 = float(np.percentile(in_view_ttas, 95))
    else:
        p50, p95 = 0.0, 0.0

    neg_total_sec = sum(sc.spec.duration_sec for sc in suite if not sc.spec.expected_incident)
    neg_weeks = max(neg_total_sec / (7.0 * 86_400.0), 1e-6)
    false_alerts_per_home_week = 0.0 if fp == 0 else round(fp / neg_weeks, 2)

    overhead_ms = (
        round(statistics.mean(o.pipeline_cpu_ms_per_frame for o in outcomes), 3)
        if outcomes
        else 0.0
    )
    # Full ONNX CPU budget estimate = 35ms baseline (RTMDet-tiny + RTMPose-s) + measured pipeline overhead
    projected_onnx_ms = round(35.0 + overhead_ms, 2)
    projected_usd = project_monthly_compute_usd(ms_per_frame_cpu=projected_onnx_ms)

    ship_gates = {
        "in_view_fall_recall_gte_90pct": in_view_recall >= 0.90,
        "long_lie_60s_detection_gte_95pct": long_lie_rate >= 0.95,
        "time_to_alert_p95_lte_60s": p95 <= 60.0,
        "false_alerts_per_home_week_lte_1": false_alerts_per_home_week <= 1.0,
        "projected_compute_lt_3usd_home_mo": projected_usd < 3.0,
    }

    return EvalSummary(
        total_scenarios=len(outcomes),
        passed_scenarios=sum(1 for o in outcomes if o.passed),
        in_view_fall_recall=round(in_view_recall, 4),
        long_lie_60s_detection_rate=round(long_lie_rate, 4),
        precision=round(precision, 4),
        time_to_alert_p50_sec=round(p50, 2),
        time_to_alert_p95_sec=round(p95, 2),
        false_alerts_total=fp,
        false_alerts_per_home_week=false_alerts_per_home_week,
        pipeline_overhead_ms_per_frame=overhead_ms,
        projected_onnx_ms_per_frame=projected_onnx_ms,
        projected_compute_usd_per_home_month=projected_usd,
        ship_gates=ship_gates,
        all_ship_gates_passed=all(ship_gates.values()),
        outcomes=outcomes,
    )
