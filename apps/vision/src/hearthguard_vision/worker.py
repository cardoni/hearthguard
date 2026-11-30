"""Durable Postgres `FOR UPDATE SKIP LOCKED` vision worker (Phase 1 runtime)."""

from __future__ import annotations

import asyncio
import json
import os
import socket
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import httpx
import structlog

from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.db.models import VisionJobRow
from hearthguard_core.db.queue import DurableJobQueue
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import TelemetryEvent
from hearthguard_ring_client.source import VideoFrame
from hearthguard_vision.overlay import encode_overlay_jpeg, render_pose_overlay_bgr
from hearthguard_vision.pipeline import VisionPipeline

logger = structlog.get_logger(__name__)

FrameBatchProvider = Callable[[VisionJobRow], Sequence[VideoFrame]]


@dataclass(frozen=True)
class ProcessedJobSummary:
    job_id: str
    camera_id: str
    frames_processed: int
    events_emitted: int
    final_camera_state: str


def _parse_bool_env(name: str, *, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


class VisionQueueWorker:
    """Claims durable `vision_jobs`, runs `VisionPipeline`, posts ADR-005 telemetry & debug overlays."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        pipeline: VisionPipeline,
        frame_provider: FrameBatchProvider,
        backend_base_url: str | None = None,
        internal_api_key: str | None = None,
        enable_debug_overlay: bool | None = None,
        http_client: httpx.AsyncClient | None = None,
        clock: Clock | None = None,
        worker_id: str | None = None,
    ) -> None:
        self._db = db
        self._queue = DurableJobQueue(is_postgres=db.is_postgres)
        self._pipeline = pipeline
        self._frame_provider = frame_provider
        self._backend_url = backend_base_url.rstrip("/") if backend_base_url else None
        self._internal_api_key = (
            internal_api_key
            if internal_api_key is not None
            else os.environ.get("HEARTHGUARD_INTERNAL_API_KEY", "")
        ).strip()
        self._enable_debug_overlay = (
            enable_debug_overlay
            if enable_debug_overlay is not None
            else _parse_bool_env("HEARTHGUARD_ENABLE_DEBUG_UI", default=False)
        )
        self._http = http_client
        self._clock: Clock = clock or SystemClock()
        self._worker_id = worker_id or f"vision-{socket.gethostname()}-{os.getpid()}"

    def _auth_headers(self) -> dict[str, str]:
        if not self._internal_api_key:
            return {}
        return {"Authorization": f"Bearer {self._internal_api_key}"}

    async def process_one_job(self) -> ProcessedJobSummary | None:
        """Claim and execute one PENDING vision job atomically; returns None if queue is empty."""
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            job = await self._queue.claim_next_job(
                session, worker_id=self._worker_id, now_ms=now_ms
            )
            if job is None:
                return None

        try:
            summary = await self._execute_job(job)
        except Exception as exc:
            logger.exception("vision_job_failed", job_id=job.job_id, camera_id=job.camera_id)
            async with self._db.session() as session, session.begin():
                await self._queue.fail_job(
                    session, job_id=job.job_id, error=str(exc), now_ms=self._clock.now_ms()
                )
            raise

        async with self._db.session() as session, session.begin():
            await self._queue.complete_job(session, job_id=job.job_id, now_ms=self._clock.now_ms())
        return summary

    async def _execute_job(self, job: VisionJobRow) -> ProcessedJobSummary:
        runtime = self._pipeline.cameras.get(job.camera_id)
        if runtime is None:
            raise KeyError(f"Camera '{job.camera_id}' not registered on vision worker")

        payload = json.loads(job.payload_json)
        emitted: list[TelemetryEvent] = []
        if job.job_type == "motion_human":
            ev_ts = int(payload.get("timestamp") or self._clock.now_ms())
            emitted.extend(runtime.state_machine.on_motion_trigger(ev_ts, "human"))

        frames = self._frame_provider(job)
        last_overlay_jpeg: bytes | None = None
        last_person_count = 0
        last_infer_ms = 0.0
        total_infer_ms = 0.0

        for vf in frames:
            res = self._pipeline.process_frame(
                vf, from_watch_poll=(job.job_type == "snapshot_watch")
            )
            emitted.extend(res.events)
            last_person_count = len(res.tracks)
            last_infer_ms = res.inference.inference_ms
            total_infer_ms += res.inference.inference_ms
            if self._enable_debug_overlay:
                overlay_bgr = render_pose_overlay_bgr(
                    vf.image_bgr,
                    res,
                    camera_state=runtime.state_machine.state,
                    zones=runtime.config.zones,
                    blur_faces=self._pipeline.home_config.blur_faces_default,
                )
                last_overlay_jpeg = encode_overlay_jpeg(overlay_bgr)

        if self._backend_url and self._http is not None:
            auth_headers = self._auth_headers()
            for ev in emitted:
                resp = await self._http.post(
                    f"{self._backend_url}/v1/telemetry",
                    json=ev.model_dump(mode="json"),
                    headers=auth_headers,
                )
                resp.raise_for_status()

            if len(frames) > 0:
                usage_resp = await self._http.post(
                    f"{self._backend_url}/v1/internal/usage",
                    json={
                        "home_id": job.home_id,
                        "org_id": self._pipeline.home_config.org_id,
                        "inference_frames": len(frames),
                        "inference_cpu_ms": round(total_infer_ms),
                        "snapshot_fetches": len(frames) if job.job_type == "snapshot_watch" else 0,
                    },
                    headers=auth_headers,
                )
                if usage_resp.status_code not in (200, 202, 404):
                    usage_resp.raise_for_status()

            if self._enable_debug_overlay and last_overlay_jpeg is not None:
                resp = await self._http.post(
                    f"{self._backend_url}/debug/frame/{job.camera_id}",
                    content=last_overlay_jpeg,
                    headers={
                        **auth_headers,
                        "Content-Type": "image/jpeg",
                        "X-Camera-State": runtime.state_machine.state.value,
                        "X-Person-Count": str(last_person_count),
                        "X-Inference-Ms": f"{last_infer_ms:.2f}",
                    },
                )
                if resp.status_code == 404:
                    logger.info(
                        "debug_overlay_disabled_on_backend",
                        camera_id=job.camera_id,
                    )
                else:
                    resp.raise_for_status()

        return ProcessedJobSummary(
            job_id=job.job_id,
            camera_id=job.camera_id,
            frames_processed=len(frames),
            events_emitted=len(emitted),
            final_camera_state=runtime.state_machine.state.value,
        )

    async def run_forever(
        self, *, poll_interval_sec: float = 0.5, stop_event: asyncio.Event
    ) -> None:
        """Continuously process queued jobs until `stop_event` is set."""
        while not stop_event.is_set():
            did_work = await self.process_one_job()
            if did_work is None:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=poll_interval_sec)
                except TimeoutError:
                    continue
