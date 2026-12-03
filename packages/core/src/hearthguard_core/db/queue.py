"""Atomic webhook deduplication and durable Postgres `FOR UPDATE SKIP LOCKED` job queue."""

from __future__ import annotations

import json
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import CursorResult, delete, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from hearthguard_core.db.models import VisionJobRow, WebhookDedupeRow

VISION_NOTIFY_CHANNEL = "hearthguard_vision_jobs"

JOB_PRIORITY_LIVE = 0
JOB_PRIORITY_NORMAL = 10
JOB_PRIORITY_BACKFILL = 100


def default_priority_for_job_type(job_type: str) -> int:
    """Assign live safety jobs highest priority so backfill never blocks real-time fall alerts."""
    if job_type in ("motion_human", "snapshot_watch", "synthetic_demo"):
        return JOB_PRIORITY_LIVE
    if job_type == "reprocess_home_day":
        return JOB_PRIORITY_BACKFILL
    return JOB_PRIORITY_NORMAL


class DurableJobQueue:
    """Postgres-native durable job queue (`ON CONFLICT DO NOTHING`, `SKIP LOCKED`, `NOTIFY`).

    Transparently runs against SQLite in fast offline tests while preserving exact
    Postgres locking and notification statements in production/staging.
    """

    def __init__(self, *, is_postgres: bool) -> None:
        self._is_postgres = is_postgres

    async def dedupe_and_enqueue_webhook(
        self,
        session: AsyncSession,
        *,
        request_id: str,
        provider: str,
        event_type: str,
        camera_id: str | None,
        home_id: str,
        job_type: str | None,
        payload: dict[str, Any],
        now_ms: int,
        priority: int | None = None,
    ) -> tuple[bool, str | None]:
        """Atomically record `request_id` and enqueue a vision job in one DB transaction.

        Returns `(accepted, job_id)`. If `request_id` was already processed, returns `(False, None)`.
        """
        values = {
            "request_id": request_id,
            "provider": provider,
            "event_type": event_type,
            "camera_id": camera_id,
            "received_at_ms": now_ms,
        }
        if self._is_postgres:
            stmt = (
                pg_insert(WebhookDedupeRow)
                .values(**values)
                .on_conflict_do_nothing(index_elements=["request_id"])
                .returning(WebhookDedupeRow.request_id)
            )
        else:
            stmt = (
                sqlite_insert(WebhookDedupeRow)
                .values(**values)
                .on_conflict_do_nothing(index_elements=["request_id"])
                .returning(WebhookDedupeRow.request_id)
            )
        inserted = (await session.execute(stmt)).scalar_one_or_none()
        if inserted is None:
            return False, None

        job_id: str | None = None
        if job_type is not None and camera_id is not None:
            job_id = str(uuid4())
            resolved_priority = (
                priority if priority is not None else default_priority_for_job_type(job_type)
            )
            job = VisionJobRow(
                job_id=job_id,
                home_id=home_id,
                camera_id=camera_id,
                job_type=job_type,
                priority=resolved_priority,
                payload_json=json.dumps(payload),
                status="PENDING",
                attempts=0,
                available_at_ms=now_ms,
                created_at_ms=now_ms,
            )
            session.add(job)
            await session.flush()
            if self._is_postgres:
                await session.execute(
                    text("SELECT pg_notify(:channel, :payload)"),
                    {"channel": VISION_NOTIFY_CHANNEL, "payload": job_id},
                )

        return True, job_id

    async def enqueue_job(
        self,
        session: AsyncSession,
        *,
        home_id: str,
        camera_id: str,
        job_type: str,
        payload: dict[str, Any],
        now_ms: int,
        available_at_ms: int | None = None,
        priority: int | None = None,
    ) -> str:
        """Enqueue a standalone vision job (e.g., history-poll fallback, WATCH snapshot, or backfill)."""
        job_id = str(uuid4())
        resolved_priority = (
            priority if priority is not None else default_priority_for_job_type(job_type)
        )
        job = VisionJobRow(
            job_id=job_id,
            home_id=home_id,
            camera_id=camera_id,
            job_type=job_type,
            priority=resolved_priority,
            payload_json=json.dumps(payload),
            status="PENDING",
            attempts=0,
            available_at_ms=available_at_ms if available_at_ms is not None else now_ms,
            created_at_ms=now_ms,
        )
        session.add(job)
        await session.flush()
        if self._is_postgres:
            await session.execute(
                text("SELECT pg_notify(:channel, :payload)"),
                {"channel": VISION_NOTIFY_CHANNEL, "payload": job_id},
            )
        return job_id

    async def claim_next_job(
        self,
        session: AsyncSession,
        *,
        worker_id: str,
        now_ms: int,
        max_priority: int | None = None,
        min_priority: int | None = None,
    ) -> VisionJobRow | None:
        """Claim one runnable PENDING job ordered by `(priority ASC, created_at_ms ASC)`."""
        stmt = select(VisionJobRow).where(
            VisionJobRow.status == "PENDING", VisionJobRow.available_at_ms <= now_ms
        )
        if max_priority is not None:
            stmt = stmt.where(VisionJobRow.priority <= max_priority)
        if min_priority is not None:
            stmt = stmt.where(VisionJobRow.priority >= min_priority)
        stmt = stmt.order_by(VisionJobRow.priority.asc(), VisionJobRow.created_at_ms.asc()).limit(1)
        if self._is_postgres:
            stmt = stmt.with_for_update(skip_locked=True)

        row = (await session.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None

        row.status = "PROCESSING"
        row.locked_by = worker_id
        row.locked_at_ms = now_ms
        row.attempts += 1
        await session.flush()
        return row

    async def has_higher_priority_pending(
        self,
        session: AsyncSession,
        *,
        priority_lt: int,
        now_ms: int,
    ) -> bool:
        """Return True if any live/higher-priority PENDING job is ready to run right now."""
        found = (
            await session.execute(
                select(VisionJobRow.job_id)
                .where(
                    VisionJobRow.status == "PENDING",
                    VisionJobRow.priority < priority_lt,
                    VisionJobRow.available_at_ms <= now_ms,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        return found is not None

    async def complete_job(self, session: AsyncSession, *, job_id: str, now_ms: int) -> None:
        row = await session.get(VisionJobRow, job_id)
        if row is not None:
            row.status = "DONE"
            row.completed_at_ms = now_ms
            row.last_error = None
            await session.flush()

    async def fail_job(
        self,
        session: AsyncSession,
        *,
        job_id: str,
        error: str,
        now_ms: int,
        retry_backoff_ms: int = 5_000,
    ) -> None:
        row = await session.get(VisionJobRow, job_id)
        if row is None:
            return
        row.last_error = error[:500]
        if row.attempts < row.max_attempts:
            row.status = "PENDING"
            row.available_at_ms = now_ms + retry_backoff_ms * (2 ** max(0, row.attempts - 1))
            row.locked_by = None
            row.locked_at_ms = None
        else:
            row.status = "FAILED"
            row.completed_at_ms = now_ms
        await session.flush()

    async def prune_expired_dedupe(
        self, session: AsyncSession, *, retention_days: int = 7, now_ms: int
    ) -> int:
        cutoff_ms = now_ms - retention_days * 86_400_000
        result = cast(
            CursorResult[Any],
            await session.execute(
                delete(WebhookDedupeRow).where(WebhookDedupeRow.received_at_ms < cutoff_ms)
            ),
        )
        return int(result.rowcount or 0)
