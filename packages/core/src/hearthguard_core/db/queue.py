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
            job = VisionJobRow(
                job_id=job_id,
                home_id=home_id,
                camera_id=camera_id,
                job_type=job_type,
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
    ) -> str:
        """Enqueue a standalone vision job (e.g., history-poll fallback or WATCH snapshot)."""
        job_id = str(uuid4())
        job = VisionJobRow(
            job_id=job_id,
            home_id=home_id,
            camera_id=camera_id,
            job_type=job_type,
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
    ) -> VisionJobRow | None:
        """Claim one runnable PENDING job using `FOR UPDATE SKIP LOCKED` on Postgres."""
        stmt = (
            select(VisionJobRow)
            .where(VisionJobRow.status == "PENDING", VisionJobRow.available_at_ms <= now_ms)
            .order_by(VisionJobRow.created_at_ms.asc())
            .limit(1)
        )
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
