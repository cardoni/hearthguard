"""Isolated chronological vision replay runner for `reprocess_home_day` backfill jobs.

Design & Safety Guarantees:
- Instantiates a fresh, ephemeral `VisionPipeline(home_cfg, engine, vlm_verifier=...)` per
  `(run_id, home_id, local_date)` — NEVER touches the live worker's stateful pipelines or
  `_last_frame_ts_by_cam`.
- Dynamically uses whatever `DetectorPoseEngine` (ONNX checkpoints, thresholds, mobility analyzer)
  is loaded on the worker, so vision model improvements apply automatically.
- Respects each home's existing opt-in VLM setting (`thresholds.vlm_enabled` + monthly cap) with
  mandatory face-blurring before any VLM call.
- Strictly video-only clip decoding (`decode_clip_bytes_video_only`, CA Penal Code §632) in memory
  with zero raw video persistence.
- Cooperatively yields to higher-priority live safety jobs and honors run cancellation between clips.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np
import structlog
from sqlalchemy import select

from hearthguard_core.clock import Clock
from hearthguard_core.config import CameraConfig, DetectionThresholds, HomeConfig
from hearthguard_core.db.models import (
    AnalyzedMediaChunkRow,
    CameraRow,
    HomeRow,
    ReprocessRunRow,
    VisionJobRow,
)
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import (
    CameraProvider,
    FrameMetadata,
    PowerSource,
    TelemetryEvent,
    TelemetryEventType,
    ZonePolygon,
)
from hearthguard_ring_client.auth import RingUnauthorizedError
from hearthguard_ring_client.ring_partner import RingPartnerClient
from hearthguard_ring_client.source import VideoFrame
from hearthguard_ring_client.transports import decode_clip_bytes_video_only
from hearthguard_vision.inference.base import DetectorPoseEngine
from hearthguard_vision.inference.vlm import (
    BudgetedVlmVerifier,
    NoOpVlmVerifier,
    SecondOpinionVerifier,
)
from hearthguard_vision.pipeline import VisionPipeline
from hearthguard_vision.worker import ProcessedJobSummary

logger = structlog.get_logger(__name__)

ReadTokenFn = Callable[[str], Awaitable[tuple[str, int]]]
Recover401Fn = Callable[[str, int], Awaitable[str | None]]
DrainLiveJobsFn = Callable[[], Awaitable[int]]


@dataclass(frozen=True)
class _CandidateClip:
    camera_id: str
    external_chunk_key: str
    start_ms: int
    end_ms: int
    source_kind: str


def _parse_power(raw: str) -> PowerSource:
    for p in PowerSource:
        if p.value == raw:
            return p
    return PowerSource.UNKNOWN


def _parse_provider(raw: str) -> CameraProvider:
    for p in CameraProvider:
        if p.value == raw:
            return p
    return CameraProvider.RING_PARTNER


def _summarize_reprocessed_clip(
    *,
    frames_analyzed: int,
    frames_with_person: int,
    max_persons: int,
    final_state: str,
    emitted: list[TelemetryEvent],
) -> str:
    if frames_analyzed <= 0:
        return "No video frames decoded during reprocessing."
    inc_ev = next(
        (e for e in emitted if e.event_type == TelemetryEventType.INCIDENT_TRIGGERED), None
    )
    if inc_ev is not None:
        det_summary = str(inc_ev.details.get("detection_summary") or "").strip()
        if det_summary:
            return f"Reprocessed {frames_analyzed} frames - {det_summary}"
        return (
            f"Reprocessed {frames_analyzed} frames - Safety alert candidate "
            f"({inc_ev.down_tier.value})."
        )
    if any(e.event_type == TelemetryEventType.NEAR_MISS for e in emitted):
        return (
            f"Reprocessed {frames_analyzed} frames - Possible slip/recovery detected "
            "(person stood back up; logged as near-miss)."
        )
    if frames_with_person > 0:
        plural = "person" if max_persons == 1 else "people"
        return (
            f"Reprocessed {frames_analyzed} frames - {max_persons} {plural} detected across "
            f"{frames_with_person} frame(s); normal activity (state: {final_state})."
        )
    return f"Reprocessed {frames_analyzed} frames - Empty room, no alerts (state: {final_state})."


def _run_clip_frames_isolated(
    *,
    pipeline: VisionPipeline,
    camera_id: str,
    frames: list[VideoFrame],
    last_ts_by_cam: dict[str, int],
    include_blurred_snapshots: bool,
) -> tuple[list[TelemetryEvent], int, int, float, str]:
    """Run one clip's frames sequentially on an isolated VisionPipeline without shifting live state."""
    runtime = pipeline.cameras[camera_id]
    emitted: list[TelemetryEvent] = []
    frames_with_person = 0
    max_persons = 0
    total_infer_ms = 0.0

    if not frames:
        return emitted, 0, 0, 0.0, runtime.state_machine.state.value

    first_ts = frames[0].metadata.timestamp_ms
    prev_ts = last_ts_by_cam.get(camera_id, 0)
    ts_offset = (prev_ts - first_ts + 50) if (prev_ts > 0 and first_ts <= prev_ts) else 0

    emitted.extend(runtime.state_machine.on_motion_trigger(first_ts + ts_offset, "human"))

    for vf in frames:
        eff_ts = vf.metadata.timestamp_ms + ts_offset
        if eff_ts <= last_ts_by_cam.get(camera_id, 0):
            eff_ts = last_ts_by_cam[camera_id] + 50
        last_ts_by_cam[camera_id] = eff_ts

        eff_vf = (
            VideoFrame(
                image_bgr=vf.image_bgr,
                metadata=vf.metadata.model_copy(update={"timestamp_ms": eff_ts}),
            )
            if eff_ts != vf.metadata.timestamp_ms
            else vf
        )
        res = pipeline.process_frame(
            eff_vf,
            from_watch_poll=False,
            include_blurred_snapshots=include_blurred_snapshots,
        )
        emitted.extend(res.events)
        pcount = len(res.tracks)
        if pcount > 0:
            frames_with_person += 1
            max_persons = max(max_persons, pcount)
        total_infer_ms += res.inference.inference_ms

    return (
        emitted,
        frames_with_person,
        max_persons,
        total_infer_ms,
        runtime.state_machine.state.value,
    )


async def execute_reprocess_home_day_job(
    *,
    db: DatabaseManager,
    engine: DetectorPoseEngine,
    ring_client: RingPartnerClient,
    read_token_fn: ReadTokenFn,
    recover_401_fn: Recover401Fn,
    clock: Clock,
    job: VisionJobRow,
    vlm_delegate: SecondOpinionVerifier | None = None,
    drain_live_jobs_fn: DrainLiveJobsFn | None = None,
) -> tuple[ProcessedJobSummary, str | None]:
    """Execute one `reprocess_home_day` backfill job with Dry-Run diff staging & live preemption."""
    from hearthguard_backend.digest import DailyDigestService
    from hearthguard_backend.notifiers import FakeNotificationDispatcher
    from hearthguard_backend.reprocess import ReprocessedChunkUpdate, ReprocessService

    payload: dict[str, Any] = json.loads(job.payload_json) if job.payload_json else {}
    run_id = str(payload["run_id"])
    item_id = str(payload["item_id"])
    home_id = str(payload.get("home_id") or job.home_id)
    window_start_ms = int(payload["window_start_ms"])
    window_end_ms = int(payload["window_end_ms"])
    respect_vlm_opt_in = bool(payload.get("respect_vlm_opt_in", True))

    silent_digest = DailyDigestService(
        db=db,
        dispatcher=FakeNotificationDispatcher(),
        clock=clock,
    )
    reprocess_svc = ReprocessService(db=db, digest_service=silent_digest, clock=clock)

    can_run = await reprocess_svc.mark_item_running(run_id, item_id)
    if not can_run:
        return (
            ProcessedJobSummary(
                job_id=job.job_id,
                camera_id=job.camera_id,
                frames_processed=0,
                events_emitted=0,
                final_camera_state="IDLE",
            ),
            "Reprocess run cancelled before start",
        )

    try:
        async with db.session() as session:
            home_row = await session.get(HomeRow, home_id)
            if home_row is None:
                await reprocess_svc.mark_item_failed(run_id, item_id, f"Home '{home_id}' not found")
                return (
                    ProcessedJobSummary(
                        job_id=job.job_id,
                        camera_id=job.camera_id,
                        frames_processed=0,
                        events_emitted=0,
                        final_camera_state="IDLE",
                    ),
                    f"Home '{home_id}' not found",
                )
            cam_rows = list(
                (
                    await session.execute(select(CameraRow).where(CameraRow.home_id == home_id))
                ).scalars()
            )
            existing_chunks = list(
                (
                    await session.execute(
                        select(AnalyzedMediaChunkRow)
                        .where(
                            AnalyzedMediaChunkRow.home_id == home_id,
                            AnalyzedMediaChunkRow.chunk_started_at_ms >= window_start_ms,
                            AnalyzedMediaChunkRow.chunk_started_at_ms <= window_end_ms,
                        )
                        .order_by(AnalyzedMediaChunkRow.chunk_started_at_ms.asc())
                    )
                ).scalars()
            )

        home_thresh = (
            DetectionThresholds.model_validate_json(home_row.thresholds_json)
            if home_row.thresholds_json.strip() not in ("", "{}")
            else DetectionThresholds()
        )
        cam_configs: list[CameraConfig] = []
        cam_by_id: dict[str, CameraRow] = {}
        for cam in cam_rows:
            cam_by_id[cam.camera_id] = cam
            raw_zones = json.loads(cam.zones_json) if cam.zones_json else []
            zones = [ZonePolygon.model_validate(z) for z in raw_zones]
            cam_thresh = (
                DetectionThresholds.model_validate_json(cam.thresholds_json)
                if cam.thresholds_json.strip() not in ("", "{}")
                else home_thresh
            )
            cam_configs.append(
                CameraConfig(
                    camera_id=cam.camera_id,
                    home_id=cam.home_id,
                    org_id=cam.org_id,
                    room_name=cam.room_name,
                    provider=_parse_provider(cam.provider),
                    power_source=_parse_power(cam.power_source),
                    zones=zones,
                    thresholds=cam_thresh,
                )
            )

        home_cfg = HomeConfig(
            home_id=home_id,
            org_id=home_row.org_id,
            display_name=home_row.display_name,
            timezone=home_row.timezone,
            blur_faces_default=home_row.blur_faces_default,
            incident_retention_days=home_row.incident_retention_days,
            cameras=cam_configs,
            thresholds=home_thresh,
        )

        # Respect each home's existing opt-in VLM setting (strictly face-blurred frames only)
        vlm_enabled_for_home = bool(home_thresh.vlm_enabled and respect_vlm_opt_in)
        budgeted_vlm = BudgetedVlmVerifier(
            delegate=vlm_delegate or NoOpVlmVerifier(),
            vlm_enabled=vlm_enabled_for_home,
            monthly_cap_per_home=home_thresh.vlm_monthly_cap_per_home,
        )
        isolated_pipeline = VisionPipeline(home_cfg, engine, vlm_verifier=budgeted_vlm)

        # Build deduplicated chronological candidate clips: union of analyzed_media_chunks + Ring history
        candidates_by_key: dict[str, _CandidateClip] = {}
        seen_cam_buckets: set[tuple[str, int]] = set()

        for ch in existing_chunks:
            if ch.source_kind.startswith("drill:"):
                continue
            start_ms = ch.chunk_started_at_ms or ch.created_at_ms
            end_ms = ch.chunk_ended_at_ms or (start_ms + 12_000)
            if end_ms <= start_ms:
                end_ms = start_ms + 12_000
            end_ms = min(end_ms, start_ms + 20_000)
            bucket = (ch.camera_id, start_ms // 5_000)
            seen_cam_buckets.add(bucket)
            candidates_by_key[ch.external_chunk_key] = _CandidateClip(
                camera_id=ch.camera_id,
                external_chunk_key=ch.external_chunk_key,
                start_ms=start_ms,
                end_ms=end_ms,
                source_kind=ch.source_kind,
            )

        # Query Ring cloud history for every linked camera with recording access
        token_cache: dict[str, tuple[str, int]] = {}
        for cam in cam_rows:
            if not cam.ring_account_id or not cam.recording_access_enabled:
                continue
            try:
                tok, tok_ver = await read_token_fn(cam.ring_account_id)
                token_cache[cam.ring_account_id] = (tok, tok_ver)
                hist_events = await ring_client.get_history_events(
                    tok, cam.camera_id, since_ms=max(0, window_start_ms - 1)
                )
            except RingUnauthorizedError:
                refreshed = await recover_401_fn(cam.ring_account_id, tok_ver)
                if not refreshed:
                    continue
                token_cache[cam.ring_account_id] = (refreshed, tok_ver + 1)
                try:
                    hist_events = await ring_client.get_history_events(
                        refreshed, cam.camera_id, since_ms=max(0, window_start_ms - 1)
                    )
                except Exception:
                    continue
            except Exception as exc:
                logger.info(
                    "reprocess_ring_history_skipped",
                    run_id=run_id,
                    camera_id=cam.camera_id,
                    error=str(exc),
                )
                continue

            for ev in hist_events:
                if ev.timestamp_ms < window_start_ms or ev.timestamp_ms > window_end_ms:
                    continue
                ext_key = f"ring_clip:{cam.camera_id}:{ev.event_id}"[:192]
                bucket = (cam.camera_id, ev.timestamp_ms // 5_000)
                if ext_key in candidates_by_key or bucket in seen_cam_buckets:
                    continue
                seen_cam_buckets.add(bucket)
                end_ms = ev.end_timestamp_ms or (ev.timestamp_ms + 12_000)
                if end_ms <= ev.timestamp_ms:
                    end_ms = ev.timestamp_ms + 12_000
                end_ms = min(end_ms, ev.timestamp_ms + 20_000)
                candidates_by_key[ext_key] = _CandidateClip(
                    camera_id=cam.camera_id,
                    external_chunk_key=ext_key,
                    start_ms=ev.timestamp_ms,
                    end_ms=end_ms,
                    source_kind="ring_clip",
                )

        ordered_clips = sorted(candidates_by_key.values(), key=lambda c: c.start_ms)
        all_emitted: list[TelemetryEvent] = []
        chunk_updates: list[ReprocessedChunkUpdate] = []
        last_ts_by_cam: dict[str, int] = {}
        clips_processed = 0
        clips_skipped = 0
        total_frames = 0
        total_infer_ms = 0.0
        total_egress_mb = 0.0

        for clip in ordered_clips:
            # 1. Cooperative cancellation check
            async with db.session() as session:
                run_row = await session.get(ReprocessRunRow, run_id)
                if run_row is None or run_row.status == "CANCELLED":
                    await reprocess_svc.mark_item_cancelled(run_id, item_id)
                    return (
                        ProcessedJobSummary(
                            job_id=job.job_id,
                            camera_id=job.camera_id,
                            frames_processed=total_frames,
                            events_emitted=len(all_emitted),
                            final_camera_state="IDLE",
                        ),
                        "Cancelled mid-run",
                    )

            # 2. Live-alert preemption: let any pending real-time fall/motion job run first
            if drain_live_jobs_fn is not None:
                with contextlib.suppress(Exception):
                    await drain_live_jobs_fn()

            cam_row = cam_by_id.get(clip.camera_id)
            if (
                cam_row is None
                or not cam_row.ring_account_id
                or not cam_row.recording_access_enabled
            ):
                clips_skipped += 1
                continue

            if clip.camera_id not in isolated_pipeline.cameras:
                isolated_pipeline.register_camera(
                    CameraConfig(
                        camera_id=clip.camera_id,
                        home_id=home_id,
                        org_id=home_cfg.org_id,
                        room_name=cam_row.room_name,
                        thresholds=home_thresh,
                    )
                )

            comp_ids = json.loads(cam_row.component_ids_json) if cam_row.component_ids_json else []
            comp_id = str(comp_ids[0]) if len(comp_ids) > 1 else None

            if cam_row.ring_account_id in token_cache:
                tok, tok_ver = token_cache[cam_row.ring_account_id]
            else:
                try:
                    tok, tok_ver = await read_token_fn(cam_row.ring_account_id)
                    token_cache[cam_row.ring_account_id] = (tok, tok_ver)
                except Exception:
                    clips_skipped += 1
                    continue

            clip_bytes: bytes | None = None
            try:
                clip_bytes = await ring_client.download_clip(
                    tok,
                    clip.camera_id,
                    start_ms=clip.start_ms,
                    end_ms=clip.end_ms,
                    component_id=comp_id,
                )
            except RingUnauthorizedError:
                refreshed = await recover_401_fn(cam_row.ring_account_id, tok_ver)
                if refreshed:
                    token_cache[cam_row.ring_account_id] = (refreshed, tok_ver + 1)
                    with contextlib.suppress(Exception):
                        clip_bytes = await ring_client.download_clip(
                            refreshed,
                            clip.camera_id,
                            start_ms=clip.start_ms,
                            end_ms=clip.end_ms,
                            component_id=comp_id,
                        )
            except Exception as dl_exc:
                logger.info(
                    "reprocess_clip_download_skipped",
                    run_id=run_id,
                    camera_id=clip.camera_id,
                    start_ms=clip.start_ms,
                    error=str(dl_exc),
                )

            decoded_frames: list[VideoFrame] = []
            resolved_source_kind = "ring_clip"
            if clip_bytes:
                total_egress_mb += len(clip_bytes) / (1024.0 * 1024.0)
                try:
                    decoded_frames = await asyncio.to_thread(
                        decode_clip_bytes_video_only,
                        clip_bytes,
                        camera_id=clip.camera_id,
                        home_id=home_id,
                        org_id=cam_row.org_id,
                        base_timestamp_ms=clip.start_ms,
                        target_fps=3.0,
                        max_frames=24,
                        provider=CameraProvider.RING_PARTNER,
                    )
                except Exception as dec_exc:
                    logger.warning(
                        "reprocess_clip_decode_failed",
                        run_id=run_id,
                        camera_id=clip.camera_id,
                        error=str(dec_exc),
                    )
                    decoded_frames = []

            # Fallback: if Ring `/media/video/download` returned 403/404 or empty, try historical snapshot
            if not decoded_frames:
                snap_bytes: bytes | None = None
                try:
                    snap_bytes = await ring_client.download_snapshot(
                        tok,
                        clip.camera_id,
                        timestamp_ms=clip.start_ms,
                        component_id=comp_id,
                    )
                except RingUnauthorizedError:
                    refreshed = await recover_401_fn(cam_row.ring_account_id, tok_ver)
                    if refreshed:
                        token_cache[cam_row.ring_account_id] = (refreshed, tok_ver + 1)
                        with contextlib.suppress(Exception):
                            snap_bytes = await ring_client.download_snapshot(
                                refreshed,
                                clip.camera_id,
                                timestamp_ms=clip.start_ms,
                                component_id=comp_id,
                            )
                except Exception as snap_exc:
                    logger.info(
                        "reprocess_snapshot_fallback_skipped",
                        run_id=run_id,
                        camera_id=clip.camera_id,
                        start_ms=clip.start_ms,
                        error=str(snap_exc),
                    )
                if snap_bytes:
                    total_egress_mb += len(snap_bytes) / (1024.0 * 1024.0)
                    arr = np.frombuffer(snap_bytes, dtype=np.uint8)
                    img_bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                    if img_bgr is not None and img_bgr.size > 0:
                        h_px, w_px = img_bgr.shape[:2]
                        decoded_frames = [
                            VideoFrame(
                                image_bgr=img_bgr.astype(np.uint8, copy=False),
                                metadata=FrameMetadata(
                                    camera_id=clip.camera_id,
                                    home_id=home_id,
                                    org_id=cam_row.org_id,
                                    timestamp_ms=clip.start_ms,
                                    width=w_px,
                                    height=h_px,
                                    frame_index=0,
                                    provider=CameraProvider.RING_PARTNER,
                                    has_audio=False,
                                ),
                            )
                        ]
                        resolved_source_kind = "history_snapshot"

            if not decoded_frames:
                clips_skipped += 1
                continue

            (
                clip_events,
                frames_with_person,
                max_persons,
                clip_infer_ms,
                final_state,
            ) = await asyncio.to_thread(
                _run_clip_frames_isolated,
                pipeline=isolated_pipeline,
                camera_id=clip.camera_id,
                frames=decoded_frames,
                last_ts_by_cam=last_ts_by_cam,
                include_blurred_snapshots=vlm_enabled_for_home,
            )
            clips_processed += 1
            total_frames += len(decoded_frames)
            total_infer_ms += clip_infer_ms
            all_emitted.extend(clip_events)

            avg_inf = clip_infer_ms / len(decoded_frames)
            inc_triggered = any(
                e.event_type == TelemetryEventType.INCIDENT_TRIGGERED for e in clip_events
            )
            chunk_updates.append(
                ReprocessedChunkUpdate(
                    external_chunk_key=clip.external_chunk_key,
                    camera_id=clip.camera_id,
                    source_kind=resolved_source_kind,
                    status="ANALYZED",
                    chunk_started_at_ms=decoded_frames[0].metadata.timestamp_ms,
                    chunk_ended_at_ms=decoded_frames[-1].metadata.timestamp_ms,
                    frames_analyzed=len(decoded_frames),
                    frames_with_person=frames_with_person,
                    persons_detected_max=max_persons,
                    avg_inference_ms=avg_inf,
                    final_camera_state=final_state,
                    incident_triggered=inc_triggered,
                    detection_summary=_summarize_reprocessed_clip(
                        frames_analyzed=len(decoded_frames),
                        frames_with_person=frames_with_person,
                        max_persons=max_persons,
                        final_state=final_state,
                        emitted=clip_events,
                    ),
                    events_list=sorted({e.event_type.value for e in clip_events}),
                )
            )

        # Flush passive mobility snapshots accumulated over the home's chronological day
        all_emitted.extend(isolated_pipeline.flush_mobility(window_end_ms))

        vlm_calls = int((budgeted_vlm.calls_by_home or {}).get(home_id, 0))
        await reprocess_svc.finalize_vision_item(
            run_id=run_id,
            item_id=item_id,
            emitted_events=all_emitted,
            chunk_updates=chunk_updates,
            clips_found=len(ordered_clips),
            clips_processed=clips_processed,
            clips_skipped_no_media=clips_skipped,
            frames_analyzed=total_frames,
            inference_cpu_ms=round(total_infer_ms),
            egress_mb=total_egress_mb,
            vlm_calls=vlm_calls,
        )

        return (
            ProcessedJobSummary(
                job_id=job.job_id,
                camera_id=job.camera_id,
                frames_processed=total_frames,
                events_emitted=len(all_emitted),
                final_camera_state="IDLE",
            ),
            None,
        )
    except Exception as exc:
        logger.exception("reprocess_home_day_failed", run_id=run_id, item_id=item_id)
        await reprocess_svc.mark_item_failed(run_id, item_id, str(exc))
        raise
