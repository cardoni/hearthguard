"""Per-home monthly compute, egress, SMS, Voice, and VLM COGS telemetry."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.db.models import HomeRow, UsageTelemetryRow
from hearthguard_core.db.session import DatabaseManager


@dataclass(frozen=True)
class UnitCostModel:
    """Reference unit-economics rates aligned to §8 ship gate (<= $2.50/home/mo COGS)."""

    cpu_usd_per_core_sec: float = 0.000018
    egress_usd_per_gb: float = 0.02
    snapshot_usd_per_1k: float = 0.002
    sms_usd_per_segment: float = 0.0085
    voice_usd_per_minute: float = 0.015
    vlm_usd_per_call: float = 0.003
    target_monthly_cogs_usd: float = 2.50


@dataclass(frozen=True)
class HomeCostReport:
    """Itemized monthly usage and estimated COGS for a single home."""

    home_id: str
    org_id: str
    billing_month: str
    inference_frames: int
    inference_cpu_ms: int
    rtsps_egress_mb: float
    snapshot_fetches: int
    sms_segments: int
    voice_minutes: float
    vlm_calls: int
    compute_usd: float
    egress_usd: float
    messaging_usd: float
    vlm_usd: float
    total_estimated_usd: float
    target_monthly_cogs_usd: float
    within_budget: bool
    budget_utilization_pct: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def current_billing_month_utc(now_ms: int) -> str:
    """Return `YYYY-MM` in UTC for deterministic monthly aggregation."""
    dt = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC)
    return dt.strftime("%Y-%m")


class CostTelemetryService:
    """Tracks per-home vision compute, RTSPS egress, SMS/Voice, and VLM costs."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        cost_model: UnitCostModel | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.db = db
        self.cost_model = cost_model or UnitCostModel()
        self.clock = clock or SystemClock()

    def _compute_report(
        self,
        *,
        home_id: str,
        org_id: str,
        billing_month: str,
        row: UsageTelemetryRow | None,
    ) -> HomeCostReport:
        m = self.cost_model
        frames = row.inference_frames if row is not None else 0
        cpu_ms = row.inference_cpu_ms if row is not None else 0
        egress_mb = row.rtsps_egress_mb if row is not None else 0.0
        snapshots = row.snapshot_fetches if row is not None else 0
        sms = row.sms_segments if row is not None else 0
        voice_min = row.voice_minutes if row is not None else 0.0
        vlm = row.vlm_calls if row is not None else 0

        compute_usd = (cpu_ms / 1000.0) * m.cpu_usd_per_core_sec
        egress_usd = (egress_mb / 1024.0) * m.egress_usd_per_gb + (
            snapshots / 1000.0
        ) * m.snapshot_usd_per_1k
        messaging_usd = sms * m.sms_usd_per_segment + voice_min * m.voice_usd_per_minute
        vlm_usd = vlm * m.vlm_usd_per_call
        total_usd = compute_usd + egress_usd + messaging_usd + vlm_usd
        util_pct = (
            (total_usd / m.target_monthly_cogs_usd) * 100.0
            if m.target_monthly_cogs_usd > 0
            else 0.0
        )

        return HomeCostReport(
            home_id=home_id,
            org_id=org_id,
            billing_month=billing_month,
            inference_frames=frames,
            inference_cpu_ms=cpu_ms,
            rtsps_egress_mb=round(egress_mb, 3),
            snapshot_fetches=snapshots,
            sms_segments=sms,
            voice_minutes=round(voice_min, 2),
            vlm_calls=vlm,
            compute_usd=round(compute_usd, 4),
            egress_usd=round(egress_usd, 4),
            messaging_usd=round(messaging_usd, 4),
            vlm_usd=round(vlm_usd, 4),
            total_estimated_usd=round(total_usd, 4),
            target_monthly_cogs_usd=m.target_monthly_cogs_usd,
            within_budget=total_usd <= m.target_monthly_cogs_usd,
            budget_utilization_pct=round(util_pct, 1),
        )

    async def record_usage(
        self,
        *,
        home_id: str,
        org_id: str = "family_default",
        inference_frames: int = 0,
        inference_cpu_ms: int = 0,
        rtsps_egress_mb: float = 0.0,
        snapshot_fetches: int = 0,
        sms_segments: int = 0,
        voice_minutes: float = 0.0,
        vlm_calls: int = 0,
        billing_month: str | None = None,
    ) -> HomeCostReport:
        now_ms = self.clock.now_ms()
        month = billing_month or current_billing_month_utc(now_ms)
        async with self.db.session() as session, session.begin():
            home = await session.get(HomeRow, home_id)
            if home is None:
                session.add(
                    HomeRow(
                        home_id=home_id,
                        org_id=org_id,
                        display_name=home_id,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                )
            else:
                org_id = home.org_id

            row = (
                await session.execute(
                    select(UsageTelemetryRow).where(
                        UsageTelemetryRow.home_id == home_id,
                        UsageTelemetryRow.billing_month == month,
                    )
                )
            ).scalar_one_or_none()

            if row is None:
                row = UsageTelemetryRow(
                    usage_id=str(uuid4()),
                    home_id=home_id,
                    org_id=org_id,
                    billing_month=month,
                    inference_frames=max(0, inference_frames),
                    inference_cpu_ms=max(0, inference_cpu_ms),
                    rtsps_egress_mb=max(0.0, rtsps_egress_mb),
                    snapshot_fetches=max(0, snapshot_fetches),
                    sms_segments=max(0, sms_segments),
                    voice_minutes=max(0.0, voice_minutes),
                    vlm_calls=max(0, vlm_calls),
                    updated_at_ms=now_ms,
                )
                session.add(row)
            else:
                row.inference_frames += max(0, inference_frames)
                row.inference_cpu_ms += max(0, inference_cpu_ms)
                row.rtsps_egress_mb += max(0.0, rtsps_egress_mb)
                row.snapshot_fetches += max(0, snapshot_fetches)
                row.sms_segments += max(0, sms_segments)
                row.voice_minutes += max(0.0, voice_minutes)
                row.vlm_calls += max(0, vlm_calls)
                row.updated_at_ms = now_ms

        return self._compute_report(
            home_id=home_id,
            org_id=org_id,
            billing_month=month,
            row=row,
        )

    async def get_home_cost_report(
        self,
        home_id: str,
        *,
        billing_month: str | None = None,
    ) -> HomeCostReport:
        now_ms = self.clock.now_ms()
        month = billing_month or current_billing_month_utc(now_ms)
        async with self.db.session() as session:
            home = await session.get(HomeRow, home_id)
            org_id = home.org_id if home is not None else "family_default"
            row = (
                await session.execute(
                    select(UsageTelemetryRow).where(
                        UsageTelemetryRow.home_id == home_id,
                        UsageTelemetryRow.billing_month == month,
                    )
                )
            ).scalar_one_or_none()
        return self._compute_report(
            home_id=home_id,
            org_id=org_id,
            billing_month=month,
            row=row,
        )

    async def get_fleet_cost_summary(
        self,
        *,
        billing_month: str | None = None,
        org_id: str | None = None,
    ) -> dict[str, Any]:
        now_ms = self.clock.now_ms()
        month = billing_month or current_billing_month_utc(now_ms)
        async with self.db.session() as session:
            stmt = select(UsageTelemetryRow).where(UsageTelemetryRow.billing_month == month)
            if org_id is not None:
                stmt = stmt.where(UsageTelemetryRow.org_id == org_id)
            rows = list((await session.execute(stmt)).scalars())

        reports = [
            self._compute_report(
                home_id=r.home_id,
                org_id=r.org_id,
                billing_month=month,
                row=r,
            )
            for r in rows
        ]
        total_usd = round(sum(r.total_estimated_usd for r in reports), 4)
        avg_usd = round(total_usd / len(reports), 4) if reports else 0.0
        over_budget = [r.home_id for r in reports if not r.within_budget]
        return {
            "billing_month": month,
            "org_id": org_id,
            "home_count": len(reports),
            "total_estimated_usd": total_usd,
            "average_home_usd": avg_usd,
            "target_monthly_cogs_usd": self.cost_model.target_monthly_cogs_usd,
            "over_budget_homes": over_budget,
            "homes": [r.to_dict() for r in reports],
        }
