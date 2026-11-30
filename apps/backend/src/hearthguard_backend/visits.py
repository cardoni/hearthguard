"""Strictly non-biometric caregiver visit log and schedule adherence checker (§5.5 & §5.7).

Logs arrival, departure, and visit duration solely from entry-door crossings and 2+ person
presence. Zero face recognition (CCPA/CPRA/BIPA), zero audio (CA §632), zero behavior scoring.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select

from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.db.models import CaregiverScheduleRow, CaregiverVisitRow
from hearthguard_core.db.session import DatabaseManager


@dataclass(frozen=True)
class ScheduleAlertCandidate:
    rule_type: str  # "caregiver_late" | "caregiver_missed" | "caregiver_short"
    dedupe_key: str
    message: str
    details: dict[str, object]


def _parse_hhmm(hhmm: str) -> tuple[int, int]:
    parts = hhmm.strip().split(":")
    return int(parts[0]), int(parts[1])


def _local_hhmm_to_epoch_ms(local_dt: datetime, hhmm: str) -> int:
    h, m = _parse_hhmm(hhmm)
    target = local_dt.replace(hour=h, minute=m, second=0, microsecond=0)
    return int(target.timestamp() * 1000)


class CaregiverVisitService:
    """Manages non-biometric caregiver visit lifecycle and schedule compliance checks."""

    def __init__(self, *, db: DatabaseManager, clock: Clock | None = None) -> None:
        self._db = db
        self._clock: Clock = clock or SystemClock()

    async def record_visit_started(
        self,
        *,
        home_id: str,
        timezone_name: str,
        arrived_at_ms: int,
        peak_concurrent_persons: int = 2,
    ) -> CaregiverVisitRow:
        """Open a new ACTIVE caregiver visit (or update existing active visit)."""
        tz = ZoneInfo(timezone_name)
        local_dt = datetime.fromtimestamp(arrived_at_ms / 1000.0, tz=UTC).astimezone(tz)
        weekday = local_dt.weekday()

        async with self._db.session() as session, session.begin():
            active_stmt = (
                select(CaregiverVisitRow)
                .where(CaregiverVisitRow.home_id == home_id, CaregiverVisitRow.status == "ACTIVE")
                .order_by(CaregiverVisitRow.arrived_at_ms.desc())
                .limit(1)
            )
            active = (await session.execute(active_stmt)).scalar_one_or_none()
            if active is not None:
                active.peak_concurrent_persons = max(
                    active.peak_concurrent_persons, peak_concurrent_persons
                )
                active.updated_at_ms = arrived_at_ms
                return active

            matched_schedule_id: str | None = None
            sched_rows = list(
                (
                    await session.execute(
                        select(CaregiverScheduleRow).where(
                            CaregiverScheduleRow.home_id == home_id,
                            CaregiverScheduleRow.enabled.is_(True),
                        )
                    )
                ).scalars()
            )
            for sched in sched_rows:
                days: list[int] = json.loads(sched.days_of_week_json)
                if weekday not in days:
                    continue
                start_ms = _local_hhmm_to_epoch_ms(local_dt, sched.start_local_hhmm)
                end_ms = _local_hhmm_to_epoch_ms(local_dt, sched.end_local_hhmm)
                # Match visits starting within 45 min before window start through window end
                if (start_ms - 45 * 60_000) <= arrived_at_ms <= end_ms:
                    matched_schedule_id = sched.schedule_id
                    break

            visit = CaregiverVisitRow(
                visit_id=str(uuid4()),
                home_id=home_id,
                schedule_id=matched_schedule_id,
                arrived_at_ms=arrived_at_ms,
                departed_at_ms=None,
                peak_concurrent_persons=max(2, peak_concurrent_persons),
                status="ACTIVE",
                notes=None,
                created_at_ms=arrived_at_ms,
                updated_at_ms=arrived_at_ms,
            )
            session.add(visit)
            return visit

    async def record_visit_ended(
        self,
        *,
        home_id: str,
        departed_at_ms: int,
    ) -> tuple[CaregiverVisitRow | None, ScheduleAlertCandidate | None]:
        """Close an ACTIVE visit and check against scheduled `min_duration_minutes`."""
        alert: ScheduleAlertCandidate | None = None
        async with self._db.session() as session, session.begin():
            stmt = (
                select(CaregiverVisitRow)
                .where(CaregiverVisitRow.home_id == home_id, CaregiverVisitRow.status == "ACTIVE")
                .order_by(CaregiverVisitRow.arrived_at_ms.desc())
                .limit(1)
            )
            visit = (await session.execute(stmt)).scalar_one_or_none()
            if visit is None:
                return None, None

            visit.departed_at_ms = max(visit.arrived_at_ms, departed_at_ms)
            duration_min = (visit.departed_at_ms - visit.arrived_at_ms) / 60_000.0
            visit.status = "COMPLETED"
            visit.updated_at_ms = departed_at_ms

            if visit.schedule_id is not None:
                sched = await session.get(CaregiverScheduleRow, visit.schedule_id)
                if sched is not None and duration_min < sched.min_duration_minutes:
                    visit.status = "SHORT"
                    visit.notes = (
                        f"Visit lasted {duration_min:.0f} min (expected >= {sched.min_duration_minutes} min "
                        f"for '{sched.label}')."
                    )
                    if sched.alert_on_late_or_missed:
                        alert = ScheduleAlertCandidate(
                            rule_type="caregiver_short",
                            dedupe_key=f"caregiver_short:{visit.visit_id}",
                            message=f"Short caregiver visit ({duration_min:.0f} min vs {sched.min_duration_minutes} min expected for {sched.label}).",
                            details={
                                "visit_id": visit.visit_id,
                                "schedule_id": sched.schedule_id,
                                "duration_minutes": round(duration_min, 1),
                                "min_duration_minutes": sched.min_duration_minutes,
                            },
                        )

            return visit, alert

    async def evaluate_schedules(
        self,
        *,
        home_id: str,
        timezone_name: str,
        now_ms: int | None = None,
    ) -> list[ScheduleAlertCandidate]:
        """Check enabled schedules for late or missed visits at `now_ms`."""
        ts_ms = now_ms if now_ms is not None else self._clock.now_ms()
        tz = ZoneInfo(timezone_name)
        local_dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).astimezone(tz)
        local_date = local_dt.strftime("%Y-%m-%d")
        weekday = local_dt.weekday()
        alerts: list[ScheduleAlertCandidate] = []

        async with self._db.session() as session, session.begin():
            schedules = list(
                (
                    await session.execute(
                        select(CaregiverScheduleRow).where(
                            CaregiverScheduleRow.home_id == home_id,
                            CaregiverScheduleRow.enabled.is_(True),
                        )
                    )
                ).scalars()
            )
            if not schedules:
                return alerts

            day_start_ms = int(
                local_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
            )
            visits_today = list(
                (
                    await session.execute(
                        select(CaregiverVisitRow).where(
                            CaregiverVisitRow.home_id == home_id,
                            CaregiverVisitRow.arrived_at_ms >= day_start_ms,
                        )
                    )
                ).scalars()
            )

            for sched in schedules:
                days: list[int] = json.loads(sched.days_of_week_json)
                if weekday not in days:
                    continue
                start_ms = _local_hhmm_to_epoch_ms(local_dt, sched.start_local_hhmm)
                end_ms = _local_hhmm_to_epoch_ms(local_dt, sched.end_local_hhmm)
                grace_ms = sched.late_grace_minutes * 60_000

                # Did any non-missed visit overlap this scheduled window?
                matched = [
                    v
                    for v in visits_today
                    if v.status != "MISSED"
                    and (
                        v.schedule_id == sched.schedule_id
                        or ((start_ms - 45 * 60_000) <= v.arrived_at_ms <= end_ms)
                    )
                ]
                if matched:
                    continue

                if ts_ms >= end_ms:
                    # Window closed with zero arrival -> log MISSED visit row once
                    already_missed = any(
                        v.status == "MISSED" and v.schedule_id == sched.schedule_id
                        for v in visits_today
                    )
                    if not already_missed:
                        session.add(
                            CaregiverVisitRow(
                                visit_id=str(uuid4()),
                                home_id=home_id,
                                schedule_id=sched.schedule_id,
                                arrived_at_ms=start_ms,
                                departed_at_ms=end_ms,
                                peak_concurrent_persons=0,
                                status="MISSED",
                                notes=f"No caregiver visit observed during {sched.start_local_hhmm}-{sched.end_local_hhmm}.",
                                created_at_ms=ts_ms,
                                updated_at_ms=ts_ms,
                            )
                        )
                    if sched.alert_on_late_or_missed:
                        alerts.append(
                            ScheduleAlertCandidate(
                                rule_type="caregiver_missed",
                                dedupe_key=f"caregiver_missed:{sched.schedule_id}:{local_date}",
                                message=(
                                    f"Missed caregiver visit: '{sched.label}' "
                                    f"({sched.start_local_hhmm}-{sched.end_local_hhmm}) had no recorded arrival."
                                ),
                                details={
                                    "schedule_id": sched.schedule_id,
                                    "local_date": local_date,
                                },
                            )
                        )
                elif ts_ms >= (start_ms + grace_ms) and sched.alert_on_late_or_missed:
                    alerts.append(
                        ScheduleAlertCandidate(
                            rule_type="caregiver_late",
                            dedupe_key=f"caregiver_late:{sched.schedule_id}:{local_date}",
                            message=(
                                f"Late caregiver visit: '{sched.label}' expected at {sched.start_local_hhmm} "
                                f"(>{sched.late_grace_minutes} min past start with no arrival yet)."
                            ),
                            details={
                                "schedule_id": sched.schedule_id,
                                "local_date": local_date,
                            },
                        )
                    )

        return alerts
