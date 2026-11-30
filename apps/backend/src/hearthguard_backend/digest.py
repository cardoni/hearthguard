"""Plain-language 8:00 PM local nightly digest generator and dispatcher (§5.5 & §5.8)."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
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

logger = structlog.get_logger(__name__)


def _fmt_local_time(ts_ms: int, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).astimezone(tz).strftime("%-I:%M %p")


class DailyDigestService:
    """Builds and delivers one single-screen plain-language daily summary per home at 8:00 PM local."""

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
    ) -> DailyDigestRow | None:
        """Build & deliver today's digest if local time >= `daily_digest_local` (idempotent per date)."""
        now_ms = self._clock.now_ms()

        async with self._db.session() as session:
            home = await session.get(HomeRow, home_id)
            if home is None:
                return None
            thresholds = DetectionThresholds.model_validate(json.loads(home.thresholds_json))
            tz = ZoneInfo(home.timezone)
            local_dt = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC).astimezone(tz)
            local_date = local_dt.strftime("%Y-%m-%d")

            dh, dm = (int(p) for p in thresholds.daily_digest_local.split(":"))
            digest_due_ms = int(
                local_dt.replace(hour=dh, minute=dm, second=0, microsecond=0).timestamp() * 1000
            )
            if not force and now_ms < digest_due_ms:
                return None

            existing = (
                await session.execute(
                    select(DailyDigestRow).where(
                        DailyDigestRow.home_id == home_id,
                        DailyDigestRow.local_date == local_date,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                return None

            day_start_ms = int(
                local_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
            )

            tel_rows = list(
                (
                    await session.execute(
                        select(TelemetryEventRow)
                        .where(
                            TelemetryEventRow.home_id == home_id,
                            TelemetryEventRow.timestamp_ms >= day_start_ms,
                            TelemetryEventRow.timestamp_ms <= now_ms,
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

        # Aggregate metrics cleanly
        activity_timestamps: list[int] = []
        room_counts: Counter[str] = Counter()
        near_miss_count = 0
        night_bed_exits = 0

        for r in tel_rows:
            payload = json.loads(r.payload_json)
            if int(payload.get("active_person_count") or 0) > 0:
                activity_timestamps.append(r.timestamp_ms)
                room_counts[r.room_name] += 1
            if r.event_type == TelemetryEventType.NEAR_MISS.value:
                near_miss_count += 1
            if (
                r.event_type == TelemetryEventType.ZONE_TRANSITION.value
                and payload.get("details", {}).get("from_zone") == "bed"
            ):
                ev_local = datetime.fromtimestamp(r.timestamp_ms / 1000.0, tz=UTC).astimezone(tz)
                if ev_local.hour >= 22 or ev_local.hour < 7:
                    night_bed_exits += 1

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
                visit_summaries.append(
                    f"Arrived {_fmt_local_time(v.arrived_at_ms, tz)} (in progress)"
                )

        online_cams = sum(1 for c in cameras if c.online_status == "online")
        offline_cams = [c.room_name for c in cameras if c.online_status != "online"]
        cam_health = (
            f"{online_cams}/{len(cameras)} online"
            if not offline_cams
            else f"{online_cams}/{len(cameras)} online (offline: {', '.join(offline_cams)})"
        )

        lines = [
            f"HearthGuard Daily Digest — {home.display_name} ({local_date})",
            f"- Activity: First seen {first_act}, last seen {last_act}.",
            f"- Nighttime bed exits: {night_bed_exits}.",
            f"- Rooms active: {top_rooms}.",
            f"- Caregiver visits: {'; '.join(visit_summaries) if visit_summaries else 'None recorded'}.",
            f"- Safety events: {len(incidents)} incident(s), {near_miss_count} near-miss(es), {len(alerts)} routine alert(s).",
            f"- Cameras: {cam_health}.",
        ]
        summary_text = "\n".join(lines)

        metrics = {
            "local_date": local_date,
            "first_activity_ms": activity_timestamps[0] if activity_timestamps else None,
            "last_activity_ms": activity_timestamps[-1] if activity_timestamps else None,
            "night_bed_exits": night_bed_exits,
            "room_activity_counts": dict(room_counts),
            "visit_count": len(visits),
            "incident_count": len(incidents),
            "near_miss_count": near_miss_count,
            "routine_alert_count": len(alerts),
            "cameras_online": online_cams,
            "cameras_total": len(cameras),
        }

        delivered_channels: list[str] = []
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

        row = DailyDigestRow(
            digest_id=str(uuid4()),
            home_id=home_id,
            local_date=local_date,
            summary_text=summary_text,
            metrics_json=json.dumps(metrics),
            delivered_channels_json=json.dumps(sorted(set(delivered_channels))),
            sent_at_ms=now_ms,
        )
        async with self._db.session() as session, session.begin():
            session.add(row)

        logger.info("daily_digest_delivered", home_id=home_id, local_date=local_date)
        return row

    async def deliver_due_digests(self) -> list[DailyDigestRow]:
        async with self._db.session() as session:
            home_ids = list((await session.execute(select(HomeRow.home_id))).scalars())
        delivered: list[DailyDigestRow] = []
        for hid in home_ids:
            row = await self.generate_for_home(hid, force=False)
            if row is not None:
                delivered.append(row)
        return delivered
