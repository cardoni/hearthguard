"""Plain-language daily summary generator and 8:00 PM local notifier (§5.5 & §5.8)."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import select

from hearthguard_backend.notifiers import ContactTarget, NotificationDispatcher
from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.config import DetectionThresholds
from hearthguard_core.db.models import (
    ActivityAlertRow,
    CameraRow,
    CaregiverVisitRow,
    ContactRow,
    DailyDigestRow,
    HomeRow,
    IncidentRow,
    TelemetryEventRow,
)
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import TelemetryEventType
from hearthguard_core.versions import get_summary_pipeline_version

logger = structlog.get_logger(__name__)


def _fmt_local_time(ts_ms: int, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).astimezone(tz).strftime("%-I:%M %p")


@dataclass(frozen=True)
class DigestTelemetrySample:
    """Normalized telemetry record used for pure daily digest computation (live or dry-run)."""

    timestamp_ms: int
    room_name: str
    event_type: str
    active_person_count: int
    details: dict[str, Any]


@dataclass(frozen=True)
class DigestVisitSample:
    """Normalized caregiver visit record used for pure daily digest computation."""

    arrived_at_ms: int
    departed_at_ms: int | None
    status: str
    notes: str | None = None


def build_daily_digest_content(
    *,
    home_display_name: str,
    local_date: str,
    tz: ZoneInfo,
    telemetry_samples: Sequence[DigestTelemetrySample],
    visits: Sequence[DigestVisitSample],
    incident_count: int,
    alert_count: int,
    cameras: Sequence[CameraRow],
) -> tuple[str, dict[str, Any]]:
    """Pure plain-language daily summary & structured metrics builder (zero DB/IO side effects)."""
    activity_timestamps: list[int] = []
    night_activity_timestamps: list[int] = []
    room_counts: Counter[str] = Counter()
    near_miss_count = 0
    night_bed_exits = 0

    for sample in telemetry_samples:
        ev_local = datetime.fromtimestamp(sample.timestamp_ms / 1000.0, tz=UTC).astimezone(tz)
        is_night = ev_local.hour >= 22 or ev_local.hour < 7
        if sample.active_person_count > 0:
            activity_timestamps.append(sample.timestamp_ms)
            room_counts[sample.room_name] += 1
            if is_night:
                night_activity_timestamps.append(sample.timestamp_ms)
        if sample.event_type == TelemetryEventType.NEAR_MISS.value:
            near_miss_count += 1
        if (
            sample.event_type == TelemetryEventType.ZONE_TRANSITION.value
            and sample.details.get("from_zone") == "bed"
            and is_night
        ):
            night_bed_exits += 1

    # Group overnight activity bursts within 10 minutes into distinct overnight trips
    overnight_trips = 0
    last_night_ts: int | None = None
    for ts in night_activity_timestamps:
        if last_night_ts is None or (ts - last_night_ts) >= 600_000:
            overnight_trips += 1
        last_night_ts = ts
    overnight_trips = max(overnight_trips, night_bed_exits)

    first_act = (
        _fmt_local_time(activity_timestamps[0], tz) if activity_timestamps else "None recorded"
    )
    last_act = (
        _fmt_local_time(activity_timestamps[-1], tz) if activity_timestamps else "None recorded"
    )
    top_rooms = (
        ", ".join(f"{room} ({cnt} events)" for room, cnt in room_counts.most_common(3))
        or "No room activity"
    )

    visit_summaries: list[str] = []
    for v in visits:
        if v.status == "MISSED":
            visit_summaries.append(f"Missed scheduled visit ({v.notes or 'no arrival'})")
        elif v.departed_at_ms is not None:
            dur_min = round((v.departed_at_ms - v.arrived_at_ms) / 60_000.0)
            visit_summaries.append(
                f"{_fmt_local_time(v.arrived_at_ms, tz)}-{_fmt_local_time(v.departed_at_ms, tz)} "
                f"({dur_min}m, {v.status.lower()})"
            )
        else:
            visit_summaries.append(f"Arrived {_fmt_local_time(v.arrived_at_ms, tz)} (in progress)")

    online_cams = sum(1 for c in cameras if c.online_status == "online")
    offline_cams = [c.room_name for c in cameras if c.online_status != "online"]
    cam_health = (
        f"{online_cams}/{len(cameras)} online"
        if not offline_cams
        else f"{online_cams}/{len(cameras)} online (offline: {', '.join(offline_cams)})"
    )

    narrative_parts: list[str] = []
    if activity_timestamps:
        primary_room = room_counts.most_common(1)[0][0]
        narrative_parts.append(
            f"Activity at {home_display_name} started around {first_act} and was most recently "
            f"seen at {last_act}, with most time spent in the {primary_room}."
        )
    else:
        narrative_parts.append(
            f"No daytime room activity has been observed at {home_display_name} yet today."
        )
    if overnight_trips == 0:
        narrative_parts.append("Overnight looked calm with no nighttime trips recorded.")
    elif overnight_trips == 1:
        narrative_parts.append("There was 1 brief overnight trip.")
    else:
        narrative_parts.append(f"There were {overnight_trips} overnight trips recorded.")
    if visits:
        completed = [v for v in visits if v.departed_at_ms is not None]
        if completed:
            narrative_parts.append(
                f"{len(completed)} caregiver visit{'s' if len(completed) != 1 else ''} "
                f"took place ({'; '.join(visit_summaries[:2])})."
            )
        else:
            narrative_parts.append(f"Caregiver visit update: {visit_summaries[0]}.")
    if incident_count or near_miss_count or alert_count:
        flags: list[str] = []
        if incident_count:
            flags.append(f"{incident_count} safety alert{'s' if incident_count != 1 else ''}")
        if near_miss_count:
            flags.append(f"{near_miss_count} near-miss{'es' if near_miss_count != 1 else ''}")
        if alert_count:
            flags.append(f"{alert_count} routine check-in{'s' if alert_count != 1 else ''}")
        narrative_parts.append(f"Worth reviewing: {', '.join(flags)}.")
    else:
        narrative_parts.append("Nothing unusual was flagged today.")
    narrative_text = " ".join(narrative_parts)

    lines = [
        f"HearthGuard Daily Digest — {home_display_name} ({local_date})",
        f"- Activity: First seen {first_act}, last seen {last_act}.",
        f"- Nighttime bed exits: {night_bed_exits}.",
        f"- Rooms active: {top_rooms}.",
        f"- Caregiver visits: {'; '.join(visit_summaries) if visit_summaries else 'None recorded'}.",
        f"- Safety events: {incident_count} incident(s), {near_miss_count} near-miss(es), {alert_count} routine alert(s).",
        f"- Cameras: {cam_health}.",
    ]
    summary_text = "\n".join(lines)

    metrics: dict[str, Any] = {
        "local_date": local_date,
        "narrative": narrative_text,
        "first_activity_ms": activity_timestamps[0] if activity_timestamps else None,
        "last_activity_ms": activity_timestamps[-1] if activity_timestamps else None,
        "night_bed_exits": night_bed_exits,
        "overnight_trips": overnight_trips,
        "room_activity_counts": dict(room_counts),
        "activity_event_count": len(activity_timestamps),
        "visit_count": len(visits),
        "incident_count": incident_count,
        "near_miss_count": near_miss_count,
        "routine_alert_count": alert_count,
        "cameras_online": online_cams,
        "cameras_total": len(cameras),
    }
    return summary_text, metrics


@dataclass(frozen=True)
class DigestRefresh:
    """Today's summary after a refresh.

    ``created`` is true when this call stored the first row for the local date.
    ``newly_notified`` is true only for the single nightly send for that date.
    """

    row: DailyDigestRow
    created: bool
    newly_notified: bool


class DailyDigestService:
    """Keeps one plain-language summary per home per local date, and notifies once at 8:00 PM."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        dispatcher: NotificationDispatcher,
        clock: Clock | None = None,
    ) -> None:
        self._db = db
        self._dispatcher = dispatcher
        self._clock: Clock = clock or SystemClock()

    async def generate_for_home(
        self,
        home_id: str,
        *,
        force: bool = False,
        target_local_date: str | None = None,
        suppress_notifications: bool = False,
        pipeline_version: str | None = None,
        reprocess_run_id: str | None = None,
    ) -> DigestRefresh | None:
        """Rewrite a home's daily summary and notify at most once for today's date.

        Today's row is upserted on every call, including before 8:00 PM, so the
        dashboard can show a summary that moves with the day. Historical dates are only
        rewritten when explicitly requested via ``target_local_date`` (e.g. during owner
        reprocessing) with ``suppress_notifications=True`` so nightly notifications are
        never re-sent. Returns None when the home does not exist.
        """
        now_ms = self._clock.now_ms()
        resolved_version = pipeline_version or get_summary_pipeline_version()

        async with self._db.session() as session:
            home = await session.get(HomeRow, home_id)
            if home is None:
                return None
            thresholds = DetectionThresholds.model_validate(json.loads(home.thresholds_json))
            tz = ZoneInfo(home.timezone)
            now_local = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC).astimezone(tz)
            today_str = now_local.strftime("%Y-%m-%d")

            if target_local_date is not None:
                local_dt = datetime.strptime(target_local_date, "%Y-%m-%d").replace(tzinfo=tz)
                local_date = target_local_date
                day_start_ms = int(
                    local_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
                )
                day_end_ms = int((local_dt + timedelta(days=1)).timestamp() * 1000) - 1
                if local_date == today_str:
                    day_end_ms = min(day_end_ms, now_ms)
                past_due = False
            else:
                local_dt = now_local
                local_date = today_str
                dh, dm = (int(p) for p in thresholds.daily_digest_local.split(":"))
                digest_due_ms = int(
                    local_dt.replace(hour=dh, minute=dm, second=0, microsecond=0).timestamp() * 1000
                )
                past_due = now_ms >= digest_due_ms
                day_start_ms = int(
                    local_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
                )
                day_end_ms = now_ms

            tel_rows = list(
                (
                    await session.execute(
                        select(TelemetryEventRow)
                        .where(
                            TelemetryEventRow.home_id == home_id,
                            TelemetryEventRow.timestamp_ms >= day_start_ms,
                            TelemetryEventRow.timestamp_ms <= day_end_ms,
                        )
                        .order_by(TelemetryEventRow.timestamp_ms.asc())
                    )
                ).scalars()
            )
            visits = list(
                (
                    await session.execute(
                        select(CaregiverVisitRow)
                        .where(
                            CaregiverVisitRow.home_id == home_id,
                            CaregiverVisitRow.arrived_at_ms >= day_start_ms,
                            CaregiverVisitRow.arrived_at_ms <= day_end_ms,
                        )
                        .order_by(CaregiverVisitRow.arrived_at_ms.asc())
                    )
                ).scalars()
            )
            incidents = list(
                (
                    await session.execute(
                        select(IncidentRow).where(
                            IncidentRow.home_id == home_id,
                            IncidentRow.created_at_ms >= day_start_ms,
                            IncidentRow.created_at_ms <= day_end_ms,
                        )
                    )
                ).scalars()
            )
            alerts = list(
                (
                    await session.execute(
                        select(ActivityAlertRow).where(
                            ActivityAlertRow.home_id == home_id,
                            ActivityAlertRow.sent_at_ms >= day_start_ms,
                            ActivityAlertRow.sent_at_ms <= day_end_ms,
                        )
                    )
                ).scalars()
            )
            cameras = list(
                (
                    await session.execute(select(CameraRow).where(CameraRow.home_id == home_id))
                ).scalars()
            )
            contacts = list(
                (
                    await session.execute(
                        select(ContactRow)
                        .where(ContactRow.home_id == home_id, ContactRow.enabled.is_(True))
                        .order_by(ContactRow.priority_order.asc())
                    )
                ).scalars()
            )

        tel_samples: list[DigestTelemetrySample] = []
        for r in tel_rows:
            payload = json.loads(r.payload_json)
            details = payload.get("details")
            tel_samples.append(
                DigestTelemetrySample(
                    timestamp_ms=r.timestamp_ms,
                    room_name=r.room_name,
                    event_type=r.event_type,
                    active_person_count=int(payload.get("active_person_count") or 0),
                    details=dict(details) if isinstance(details, dict) else {},
                )
            )
        visit_samples = [
            DigestVisitSample(
                arrived_at_ms=v.arrived_at_ms,
                departed_at_ms=v.departed_at_ms,
                status=v.status,
                notes=v.notes,
            )
            for v in visits
        ]
        summary_text, metrics = build_daily_digest_content(
            home_display_name=home.display_name,
            local_date=local_date,
            tz=tz,
            telemetry_samples=tel_samples,
            visits=visit_samples,
            incident_count=len(incidents),
            alert_count=len(alerts),
            cameras=cameras,
        )

        async with (
            self._db.session() as session,
            session.begin(),
            self._db.advisory_xact_lock(session, f"daily_digest:{home_id}:{local_date}"),
        ):
            current = (
                await session.execute(
                    select(DailyDigestRow).where(
                        DailyDigestRow.home_id == home_id,
                        DailyDigestRow.local_date == local_date,
                    )
                )
            ).scalar_one_or_none()
            created = current is None
            notify = (
                (not suppress_notifications)
                and target_local_date is None
                and thresholds.daily_digest_enabled
                and past_due
                and (current is None or current.notified_at_ms is None)
            )
            delivered_channels: list[str] = []
            if notify:
                for c in contacts:
                    target = ContactTarget(
                        contact_id=c.contact_id,
                        display_name=c.display_name,
                        phone_e164=c.phone_e164,
                        email=c.email,
                        push_subscription_json=c.push_subscription_json,
                        channels=tuple(json.loads(c.channels_json)),
                    )
                    if "sms" in target.channels and target.phone_e164:
                        res = await self._dispatcher.send_sms(target, body=summary_text)
                        if res.ok:
                            delivered_channels.append("sms")
                    if "push" in target.channels:
                        res = await self._dispatcher.send_push(
                            target,
                            title=f"Daily Digest ({local_date})",
                            body=summary_text,
                            ack_url="",
                        )
                        if res.ok:
                            delivered_channels.append("push")

            channel_json = json.dumps(sorted(set(delivered_channels)))
            if current is None:
                current = DailyDigestRow(
                    digest_id=str(uuid4()),
                    home_id=home_id,
                    local_date=local_date,
                    summary_text=summary_text,
                    metrics_json=json.dumps(metrics),
                    delivered_channels_json=channel_json if notify else "[]",
                    pipeline_version=resolved_version,
                    reprocess_run_id=reprocess_run_id,
                    sent_at_ms=now_ms,
                    notified_at_ms=now_ms if notify else None,
                )
                session.add(current)
            else:
                current.summary_text = summary_text
                current.metrics_json = json.dumps(metrics)
                current.pipeline_version = resolved_version
                if reprocess_run_id is not None:
                    current.reprocess_run_id = reprocess_run_id
                current.sent_at_ms = now_ms
                if notify:
                    current.delivered_channels_json = channel_json
                    current.notified_at_ms = now_ms
            row = current

        logger.info(
            "daily_digest_refreshed",
            home_id=home_id,
            local_date=local_date,
            created=created,
            newly_notified=notify,
            forced=force,
            suppressed=suppress_notifications,
            pipeline_version=resolved_version,
        )
        return DigestRefresh(row=row, created=created, newly_notified=notify)

    async def deliver_due_digests(self) -> list[DailyDigestRow]:
        """Refresh every home's summary for today. Return only rows whose nightly notice just went out."""
        async with self._db.session() as session:
            home_ids = list((await session.execute(select(HomeRow.home_id))).scalars())
        delivered: list[DailyDigestRow] = []
        for hid in home_ids:
            refreshed = await self.generate_for_home(hid, force=False)
            if refreshed is not None and refreshed.newly_notified:
                delivered.append(refreshed.row)
        return delivered
