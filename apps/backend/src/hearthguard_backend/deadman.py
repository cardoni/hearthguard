"""Independent external dead-man pipeline watchdog (§4 & ADR-001).

Records service heartbeats in Postgres AND pings an independent external check-in URL
(e.g., Healthchecks.io free tier or standalone Cloudflare Worker cron) so a full VM/region
outage still pages the operator.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx
import structlog
from sqlalchemy import select

from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.db.models import DeadManHeartbeatRow
from hearthguard_core.db.session import DatabaseManager

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class WatchdogStatus:
    service_name: str
    last_heartbeat_ms: int
    age_sec: float
    stale: bool
    external_ping_ok: bool


class DeadManWatchdog:
    """Tracks service liveness and emits external dead-man heartbeats."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        external_ping_url: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        clock: Clock | None = None,
        stale_threshold_sec: float = 180.0,
    ) -> None:
        self._db = db
        self._external_url = external_ping_url.strip() if external_ping_url else None
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(5.0))
        self._clock: Clock = clock or SystemClock()
        self._stale_ms = round(stale_threshold_sec * 1000)

    @property
    def external_ping_url(self) -> str | None:
        return self._external_url

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def beat(self, service_name: str, *, details: dict[str, Any] | None = None) -> bool:
        """Record a heartbeat for `service_name` and ping the external watchdog URL if configured."""
        now_ms = self._clock.now_ms()
        ext_ok = True
        ext_ping_ms: int | None = None

        if self._external_url:
            try:
                resp = await self._client.post(
                    self._external_url,
                    json={
                        "service": service_name,
                        "timestamp_ms": now_ms,
                        "details": details or {},
                    },
                )
                resp.raise_for_status()
                ext_ok = True
                ext_ping_ms = now_ms
            except Exception as exc:
                ext_ok = False
                logger.error("deadman_external_ping_failed", service=service_name, error=str(exc))

        async with self._db.session() as session, session.begin():
            row = await session.get(DeadManHeartbeatRow, service_name)
            if row is None:
                session.add(
                    DeadManHeartbeatRow(
                        service_name=service_name,
                        last_heartbeat_ms=now_ms,
                        external_ping_ok=ext_ok,
                        last_external_ping_ms=ext_ping_ms,
                        details_json=json.dumps(details or {}),
                    )
                )
            else:
                row.last_heartbeat_ms = now_ms
                row.external_ping_ok = ext_ok
                if ext_ping_ms is not None:
                    row.last_external_ping_ms = ext_ping_ms
                row.details_json = json.dumps(details or {})

        return ext_ok

    async def evaluate_health(self) -> list[WatchdogStatus]:
        """Return freshness status for all registered services."""
        now_ms = self._clock.now_ms()
        async with self._db.session() as session:
            rows = list((await session.execute(select(DeadManHeartbeatRow))).scalars())
        return [
            WatchdogStatus(
                service_name=r.service_name,
                last_heartbeat_ms=r.last_heartbeat_ms,
                age_sec=round(max(0.0, (now_ms - r.last_heartbeat_ms) / 1000.0), 1),
                stale=(now_ms - r.last_heartbeat_ms) > self._stale_ms,
                external_ping_ok=r.external_ping_ok,
            )
            for r in rows
        ]
