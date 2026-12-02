"""Grounded home insights: Today & Overnight Timeline, Ask HearthGuard Q&A, and Multi-Week Trends.

Privacy & Safety Architecture:
- Operates strictly on structured non-biometric telemetry, visits, digests, alerts, and incidents.
- Zero external video egress by default (optional Phase 2 face-blurred VLM hook cleanly isolated).
- Always honest about what cameras observed vs. what rooms/events are out of view.
- General-wellness observations only — never medical diagnosis or emergency dispatch.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import select

from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.config import DetectionThresholds
from hearthguard_core.db.models import (
    ActivityAlertRow,
    CameraLiveFrameRow,
    CameraRow,
    CaregiverVisitRow,
    DailyDigestRow,
    HomeRow,
    HomeStateRow,
    IncidentRow,
    TelemetryEventRow,
)
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import TelemetryEventType, ZoneType

GENERAL_WELLNESS_DISCLAIMER = (
    "HearthGuard is a general-wellness awareness tool, not a medical device. "
    "These observations summarize camera-detected activity patterns and do not diagnose "
    "medical conditions or contact emergency services."
)


class SceneQnAProvider(Protocol):
    """Optional Phase 2 face-blurred VLM provider hook (disabled unless explicitly opted-in)."""

    async def answer_visual_question(
        self, *, home_id: str, question: str, blurred_frame_b64: str | None
    ) -> str | None: ...


def _fmt_time(ts_ms: int, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).astimezone(tz).strftime("%-I:%M %p")


def _fmt_date_label(local_date: str) -> str:
    try:
        dt = datetime.strptime(local_date, "%Y-%m-%d")
        return dt.strftime("%a, %b %-d")
    except ValueError:
        return local_date


def _hhmm_to_minutes(hhmm: str) -> int:
    h, m = hhmm.strip().split(":")
    return int(h) * 60 + int(m)


def _minutes_to_clock(minutes: float) -> str:
    total = round(minutes) % 1440
    h = total // 60
    m = total % 60
    suffix = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12}:{m:02d} {suffix}"


def _night_window_bounds_ms(
    local_day: datetime,
    tz: ZoneInfo,
    start_hhmm: str,
    end_hhmm: str,
) -> tuple[int, int]:
    """Return [start_ms, end_ms] for the overnight window ending on `local_day` morning."""
    sh, sm = (int(p) for p in start_hhmm.split(":"))
    eh, em = (int(p) for p in end_hhmm.split(":"))
    end_dt = local_day.replace(hour=eh, minute=em, second=0, microsecond=0, tzinfo=tz)
    if sh > eh or (sh == eh and sm >= em):
        prev_day = local_day - timedelta(days=1)
        start_dt = prev_day.replace(hour=sh, minute=sm, second=0, microsecond=0, tzinfo=tz)
    else:
        start_dt = local_day.replace(hour=sh, minute=sm, second=0, microsecond=0, tzinfo=tz)
    return int(start_dt.timestamp() * 1000), int(end_dt.timestamp() * 1000)


@dataclass
class _NightTrip:
    start_ms: int
    end_ms: int
    rooms: list[str]
    door_opened: bool = False


def _cluster_night_trips(
    rows: list[TelemetryEventRow],
    *,
    gap_ms: int = 600_000,
) -> list[_NightTrip]:
    """Group bursty overnight room events into calm, human-readable overnight trips."""
    trips: list[_NightTrip] = []
    for r in rows:
        payload = json.loads(r.payload_json)
        active = int(payload.get("active_person_count") or 0) > 0
        is_door = (
            r.event_type == TelemetryEventType.ZONE_TRANSITION.value
            and payload.get("zone_type") == ZoneType.ENTRY_DOOR.value
        )
        is_bed_exit = (
            r.event_type == TelemetryEventType.ZONE_TRANSITION.value
            and payload.get("details", {}).get("from_zone") == ZoneType.BED.value
        )
        if not (active or is_door or is_bed_exit):
            continue
        if not trips or (r.timestamp_ms - trips[-1].end_ms) >= gap_ms:
            trips.append(
                _NightTrip(
                    start_ms=r.timestamp_ms,
                    end_ms=r.timestamp_ms,
                    rooms=[r.room_name],
                    door_opened=is_door,
                )
            )
        else:
            cur = trips[-1]
            cur.end_ms = max(cur.end_ms, r.timestamp_ms)
            if r.room_name not in cur.rooms:
                cur.rooms.append(r.room_name)
            if is_door:
                cur.door_opened = True
    return trips


class HomeInsightsService:
    """Computes Today & Overnight Story timelines, Ask HearthGuard Q&A, and Multi-Week Trends."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        clock: Clock | None = None,
        scene_qna: SceneQnAProvider | None = None,
    ) -> None:
        self._db = db
        self._clock: Clock = clock or SystemClock()
        self._scene_qna = scene_qna

    async def get_timeline(
        self,
        home_id: str,
        *,
        local_date: str | None = None,
    ) -> dict[str, Any] | None:
        """Build chronological Today's Story + Last Night's Story for a home."""
        now_ms = self._clock.now_ms()
        async with self._db.session() as session:
            home = await session.get(HomeRow, home_id)
            if home is None:
                return None
            thresholds = DetectionThresholds.model_validate(json.loads(home.thresholds_json))
            tz = ZoneInfo(home.timezone)
            now_local = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC).astimezone(tz)
            if local_date:
                target_day = datetime.strptime(local_date, "%Y-%m-%d").replace(tzinfo=tz)
            else:
                target_day = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
                local_date = target_day.strftime("%Y-%m-%d")

            day_start_ms = int(
                target_day.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
            )
            day_end_ms = int((target_day + timedelta(days=1)).timestamp() * 1000) - 1
            night_start_ms, night_end_ms = _night_window_bounds_ms(
                target_day,
                tz,
                thresholds.night_window_start_local,
                thresholds.night_window_end_local,
            )
            query_start_ms = min(day_start_ms, night_start_ms)

            tel_rows = list(
                (
                    await session.execute(
                        select(TelemetryEventRow)
                        .where(
                            TelemetryEventRow.home_id == home_id,
                            TelemetryEventRow.timestamp_ms >= query_start_ms,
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
            alerts = list(
                (
                    await session.execute(
                        select(ActivityAlertRow)
                        .where(
                            ActivityAlertRow.home_id == home_id,
                            ActivityAlertRow.sent_at_ms >= query_start_ms,
                            ActivityAlertRow.sent_at_ms <= day_end_ms,
                        )
                        .order_by(ActivityAlertRow.sent_at_ms.asc())
                    )
                ).scalars()
            )
            incidents = list(
                (
                    await session.execute(
                        select(IncidentRow)
                        .where(
                            IncidentRow.home_id == home_id,
                            IncidentRow.created_at_ms >= day_start_ms,
                            IncidentRow.created_at_ms <= day_end_ms,
                        )
                        .order_by(IncidentRow.created_at_ms.asc())
                    )
                ).scalars()
            )

        # 1. Overnight Story (window ending this morning)
        night_rows = [r for r in tel_rows if night_start_ms <= r.timestamp_ms <= night_end_ms]
        trips = _cluster_night_trips(night_rows)
        night_alerts = [
            a
            for a in alerts
            if night_start_ms <= a.sent_at_ms <= night_end_ms
            and a.rule_type
            in ("night_out_of_bed", "night_entry_door", "night_restlessness", "bathroom_dwell")
        ]
        unusual_night = (
            len(trips) >= thresholds.night_restlessness_threshold
            or any(t.door_opened for t in trips)
            or len(night_alerts) > 0
        )
        if not trips:
            night_headline = "Quiet night — no overnight activity recorded"
            night_summary = (
                f"No overnight movement was detected between {thresholds.night_window_start_local} "
                f"and {thresholds.night_window_end_local}."
            )
        elif unusual_night:
            night_headline = (
                f"Unusual night — {len(trips)} overnight trip{'s' if len(trips) != 1 else ''}"
            )
            if any(t.door_opened for t in trips):
                night_summary = (
                    "Unexpected nighttime entry-door activity was noticed overnight. "
                    "Review the timeline below."
                )
            else:
                night_summary = (
                    f"{len(trips)} overnight trips were observed (above the usual "
                    f"quiet threshold of {thresholds.night_restlessness_threshold})."
                )
        else:
            first_trip = trips[0]
            dur_min = max(1, round((first_trip.end_ms - first_trip.start_ms) / 60_000.0))
            night_headline = (
                f"Ordinary night — {len(trips)} brief trip{'s' if len(trips) != 1 else ''}"
            )
            night_summary = (
                f"A brief trip around {_fmt_time(first_trip.start_ms, tz)} "
                f"({dur_min} min in {', '.join(first_trip.rooms)}). "
                "Ordinary nighttime activity waited quietly for morning."
            )

        overnight_payload = {
            "status": "unusual" if unusual_night else "quiet",
            "window_label": f"{thresholds.night_window_start_local} - {thresholds.night_window_end_local}",
            "trip_count": len(trips),
            "threshold": thresholds.night_restlessness_threshold,
            "alerts_fired": len(night_alerts),
            "headline": night_headline,
            "summary": night_summary,
            "trips": [
                {
                    "start_ms": t.start_ms,
                    "end_ms": t.end_ms,
                    "time_label": _fmt_time(t.start_ms, tz),
                    "duration_minutes": max(1, round((t.end_ms - t.start_ms) / 60_000.0)),
                    "rooms": t.rooms,
                    "door_opened": t.door_opened,
                }
                for t in trips
            ],
        }

        # 2. Chronological Today's Story (deduped room milestones + visits + alerts + incidents)
        moments: list[dict[str, Any]] = []
        day_rows = [r for r in tel_rows if day_start_ms <= r.timestamp_ms <= day_end_ms]

        last_room: str | None = None
        last_moment_ms = 0
        first_morning_logged = False
        for r in day_rows:
            payload = json.loads(r.payload_json)
            active = int(payload.get("active_person_count") or 0) > 0
            ev_local = datetime.fromtimestamp(r.timestamp_ms / 1000.0, tz=UTC).astimezone(tz)

            if r.event_type == TelemetryEventType.NEAR_MISS.value:
                moments.append(
                    {
                        "id": f"nm-{r.event_id}",
                        "timestamp_ms": r.timestamp_ms,
                        "time_label": _fmt_time(r.timestamp_ms, tz),
                        "category": "safety",
                        "severity": "warning",
                        "room_name": r.room_name,
                        "title": "Brief balance wobble / near-miss",
                        "detail": f"Quickly recovered in the {r.room_name}.",
                    }
                )
                continue

            if r.event_type == TelemetryEventType.STOOD_BACK_UP.value:
                moments.append(
                    {
                        "id": f"up-{r.event_id}",
                        "timestamp_ms": r.timestamp_ms,
                        "time_label": _fmt_time(r.timestamp_ms, tz),
                        "category": "safety",
                        "severity": "ok",
                        "room_name": r.room_name,
                        "title": "Up and moving again",
                        "detail": f"Movement resumed in the {r.room_name}.",
                    }
                )
                continue

            if r.event_type == TelemetryEventType.ZONE_TRANSITION.value:
                zone_type = payload.get("zone_type")
                if zone_type == ZoneType.ENTRY_DOOR.value:
                    moments.append(
                        {
                            "id": f"door-{r.event_id}",
                            "timestamp_ms": r.timestamp_ms,
                            "time_label": _fmt_time(r.timestamp_ms, tz),
                            "category": "doorway",
                            "severity": "warning"
                            if (ev_local.hour >= 22 or ev_local.hour < 6)
                            else "info",
                            "room_name": r.room_name,
                            "title": "Front door activity",
                            "detail": f"Entry doorway crossed near {r.room_name}.",
                        }
                    )
                    continue

            if active:
                if not first_morning_logged and ev_local.hour >= 5:
                    first_morning_logged = True
                    last_room = r.room_name
                    last_moment_ms = r.timestamp_ms
                    moments.append(
                        {
                            "id": f"wake-{r.event_id}",
                            "timestamp_ms": r.timestamp_ms,
                            "time_label": _fmt_time(r.timestamp_ms, tz),
                            "category": "routine",
                            "severity": "ok",
                            "room_name": r.room_name,
                            "title": "Up for the day",
                            "detail": f"First morning activity noticed in the {r.room_name}.",
                        }
                    )
                elif r.room_name != last_room or (r.timestamp_ms - last_moment_ms) >= 1_800_000:
                    last_room = r.room_name
                    last_moment_ms = r.timestamp_ms
                    moments.append(
                        {
                            "id": f"act-{r.event_id}",
                            "timestamp_ms": r.timestamp_ms,
                            "time_label": _fmt_time(r.timestamp_ms, tz),
                            "category": "activity",
                            "severity": "info",
                            "room_name": r.room_name,
                            "title": f"Active in {r.room_name}",
                            "detail": "Ordinary movement observed.",
                        }
                    )

        for v in visits:
            moments.append(
                {
                    "id": f"visit-in-{v.visit_id}",
                    "timestamp_ms": v.arrived_at_ms,
                    "time_label": _fmt_time(v.arrived_at_ms, tz),
                    "category": "caregiver",
                    "severity": "ok",
                    "room_name": "Shared rooms",
                    "title": "Caregiver or visitor arrived",
                    "detail": (
                        f"Non-biometric arrival logged (up to {v.peak_concurrent_persons} people present)."
                    ),
                }
            )
            if v.departed_at_ms is not None:
                dur = max(1, round((v.departed_at_ms - v.arrived_at_ms) / 60_000.0))
                moments.append(
                    {
                        "id": f"visit-out-{v.visit_id}",
                        "timestamp_ms": v.departed_at_ms,
                        "time_label": _fmt_time(v.departed_at_ms, tz),
                        "category": "caregiver",
                        "severity": "warning" if v.status in ("SHORT", "MISSED") else "ok",
                        "room_name": "Shared rooms",
                        "title": f"Visit ended ({dur} min)",
                        "detail": v.notes or f"Visit status: {v.status.lower()}.",
                    }
                )

        for al in alerts:
            if al.sent_at_ms < day_start_ms:
                continue
            moments.append(
                {
                    "id": f"alert-{al.alert_id}",
                    "timestamp_ms": al.sent_at_ms,
                    "time_label": _fmt_time(al.sent_at_ms, tz),
                    "category": "alert",
                    "severity": "danger" if al.severity == "URGENT" else "warning",
                    "room_name": home.display_name,
                    "title": al.rule_type.replace("_", " ").title(),
                    "detail": al.message,
                }
            )

        for inc in incidents:
            moments.append(
                {
                    "id": f"inc-{inc.incident_id}",
                    "timestamp_ms": inc.created_at_ms,
                    "time_label": _fmt_time(inc.created_at_ms, tz),
                    "category": "incident",
                    "severity": "danger" if inc.status == "OPEN" else "warning",
                    "room_name": inc.room_name,
                    "title": f"Possible fall in {inc.room_name}",
                    "detail": (
                        f"Status: {inc.status.replace('_', ' ').title()}"
                        + (f" · Acknowledged by {inc.acked_by}" if inc.acked_by else "")
                    ),
                    "incident_id": inc.incident_id,
                }
            )

        moments.sort(key=lambda m: int(m["timestamp_ms"]), reverse=True)

        return {
            "home_id": home_id,
            "display_name": home.display_name,
            "local_date": local_date,
            "timezone": home.timezone,
            "overnight": overnight_payload,
            "moments": moments[:40],
        }

    async def answer_question(
        self,
        home_id: str,
        question: str,
    ) -> dict[str, Any] | None:
        """Grounded zero-egress Ask HearthGuard Q&A over structured home history."""
        cleaned = question.strip()
        q = cleaned.lower()
        now_ms = self._clock.now_ms()

        async with self._db.session() as session:
            home = await session.get(HomeRow, home_id)
            if home is None:
                return None
            tz = ZoneInfo(home.timezone)
            now_local = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC).astimezone(tz)
            day_start_ms = int(
                now_local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
            )
            week_start_ms = now_ms - 7 * 86_400_000

            state = await session.get(HomeStateRow, home_id)
            cameras = list(
                (
                    await session.execute(select(CameraRow).where(CameraRow.home_id == home_id))
                ).scalars()
            )
            visits = list(
                (
                    await session.execute(
                        select(CaregiverVisitRow)
                        .where(
                            CaregiverVisitRow.home_id == home_id,
                            CaregiverVisitRow.arrived_at_ms >= week_start_ms,
                        )
                        .order_by(CaregiverVisitRow.arrived_at_ms.desc())
                    )
                ).scalars()
            )
            incidents = list(
                (
                    await session.execute(
                        select(IncidentRow)
                        .where(
                            IncidentRow.home_id == home_id,
                            IncidentRow.created_at_ms >= week_start_ms,
                        )
                        .order_by(IncidentRow.created_at_ms.desc())
                    )
                ).scalars()
            )
            alerts = list(
                (
                    await session.execute(
                        select(ActivityAlertRow)
                        .where(
                            ActivityAlertRow.home_id == home_id,
                            ActivityAlertRow.sent_at_ms >= week_start_ms,
                        )
                        .order_by(ActivityAlertRow.sent_at_ms.desc())
                    )
                ).scalars()
            )
            live_frames = list(
                (
                    await session.execute(
                        select(CameraLiveFrameRow)
                        .where(CameraLiveFrameRow.home_id == home_id)
                        .order_by(CameraLiveFrameRow.updated_at_ms.desc())
                    )
                ).scalars()
            )
            today_tel = list(
                (
                    await session.execute(
                        select(TelemetryEventRow)
                        .where(
                            TelemetryEventRow.home_id == home_id,
                            TelemetryEventRow.timestamp_ms >= day_start_ms,
                        )
                        .order_by(TelemetryEventRow.timestamp_ms.asc())
                    )
                ).scalars()
            )

        timeline = await self.get_timeline(home_id)
        overnight = (timeline or {}).get("overnight", {})
        moments = (timeline or {}).get("moments", [])

        covered_rooms = [c.room_name for c in cameras]
        coverage_note = (
            f"Covered rooms: {', '.join(covered_rooms)} (video-only, zero audio, zero facial recognition)."
            if covered_rooms
            else "No cameras are currently connected to this home yet."
        )
        latest_frame = live_frames[0].overlay_jpeg_b64 if live_frames else None
        attached_frame: str | None = None
        cited_moments: list[dict[str, Any]] = []
        confidence: str = "high"
        grounding = "structured_telemetry"
        suggested = [
            "How was last night?",
            "Was the caregiver here today?",
            "Has activity started this morning?",
            "Anything flagged this week?",
        ]

        # Intent 1: Visual-only scene questions (meals, stove, medication, exact object state)
        if re.search(
            r"\b(eat|ate|lunch|breakfast|dinner|meal|food|stove|oven|burner|meds|medication|pill|pills|nap|napped|sleeping)\b",
            q,
        ):
            kitchen_cams = [c for c in cameras if "kitchen" in c.room_name.lower()]
            kitchen_events = [
                r
                for r in today_tel
                if "kitchen" in r.room_name.lower()
                and int(json.loads(r.payload_json).get("active_person_count") or 0) > 0
            ]
            if self._scene_qna is not None and latest_frame is not None:
                vlm_ans = await self._scene_qna.answer_visual_question(
                    home_id=home_id, question=cleaned, blurred_frame_b64=latest_frame
                )
                if vlm_ans:
                    return {
                        "question": cleaned,
                        "answer": vlm_ans,
                        "grounding": "face_blurred_vlm",
                        "confidence": "medium",
                        "cited_moments": moments[:3],
                        "attached_frame_b64": latest_frame,
                        "coverage_note": coverage_note,
                        "suggested_followups": suggested,
                        "disclaimer": GENERAL_WELLNESS_DISCLAIMER,
                    }

            if re.search(r"\b(eat|ate|lunch|breakfast|dinner|meal|food|stove|oven|burner)\b", q):
                if kitchen_events:
                    first_k = _fmt_time(kitchen_events[0].timestamp_ms, tz)
                    last_k = _fmt_time(kitchen_events[-1].timestamp_ms, tz)
                    answer = (
                        f"I can't verify specific meals or whether appliances are on without visual scene analysis enabled, "
                        f"but I did see activity in the Kitchen today between {first_k} and {last_k} "
                        f"({len(kitchen_events)} active moment{'s' if len(kitchen_events) != 1 else ''})."
                    )
                    attached_frame = next(
                        (
                            f.overlay_jpeg_b64
                            for f in live_frames
                            if any(
                                c.camera_id == f.camera_id and "kitchen" in c.room_name.lower()
                                for c in cameras
                            )
                        ),
                        latest_frame,
                    )
                elif kitchen_cams:
                    answer = (
                        "I haven't seen activity in the Kitchen today, and HearthGuard keeps visual scene "
                        "analysis off by default for zero-egress privacy, so I can't confirm meals or stove state directly."
                    )
                else:
                    answer = (
                        "I can't tell — there isn't a Kitchen camera connected to this home, and HearthGuard "
                        "never guesses about rooms it cannot see."
                    )
                confidence = "limited"
                cited_moments = [
                    m for m in moments if "kitchen" in str(m.get("room_name", "")).lower()
                ][:3]
            else:
                answer = (
                    "I can't confirm medication intake or bedroom naps directly — HearthGuard uses anonymous "
                    "room-level movement and posture signals rather than close-up object or bedroom surveillance."
                )
                confidence = "limited"

        # Intent 2: Overnight / sleep / last night
        elif re.search(r"\b(night|overnight|sleep|asleep|bed|up in the night|wander)\b", q):
            trip_count = int(overnight.get("trip_count", 0))
            if trip_count == 0:
                answer = (
                    f"Last night looked calm at {home.display_name}. No overnight trips were recorded "
                    f"during the {overnight.get('window_label', '22:00 - 06:30')} quiet window."
                )
            else:
                trip_bits = [
                    f"{t['time_label']} ({t['duration_minutes']} min in {', '.join(t['rooms'])})"
                    for t in overnight.get("trips", [])[:4]
                ]
                answer = (
                    f"{overnight.get('headline', 'Overnight update')}: {overnight.get('summary', '')} "
                    f"Recorded trips: {'; '.join(trip_bits)}."
                )
            cited_moments = [
                {
                    "id": f"night-{idx}",
                    "timestamp_ms": t["start_ms"],
                    "time_label": t["time_label"],
                    "category": "night",
                    "severity": "warning" if t.get("door_opened") else "info",
                    "room_name": ", ".join(t["rooms"]),
                    "title": "Overnight movement",
                    "detail": f"Lasted ~{t['duration_minutes']} min.",
                }
                for idx, t in enumerate(overnight.get("trips", [])[:4])
            ]

        # Intent 3: Caregiver / visitor
        elif re.search(
            r"\b(caregiver|aide|nurse|visit|visitor|someone come|anyone come|company)\b", q
        ):
            today_visits = [v for v in visits if v.arrived_at_ms >= day_start_ms]
            if today_visits:
                parts: list[str] = []
                for v in today_visits[:3]:
                    arr = _fmt_time(v.arrived_at_ms, tz)
                    if v.departed_at_ms is not None:
                        dep = _fmt_time(v.departed_at_ms, tz)
                        dur = max(1, round((v.departed_at_ms - v.arrived_at_ms) / 60_000.0))
                        parts.append(
                            f"arrived at {arr} and left at {dep} ({dur} min, {v.status.lower()})"
                        )
                    else:
                        parts.append(f"arrived at {arr} and is currently in progress")
                answer = (
                    f"Yes — {len(today_visits)} visit{'s' if len(today_visits) != 1 else ''} logged today "
                    f"(strictly non-biometric arrival/occupancy counts): {'; '.join(parts)}."
                )
                cited_moments = [m for m in moments if m.get("category") == "caregiver"][:4]
            elif visits:
                last_v = visits[0]
                last_day = (
                    datetime.fromtimestamp(last_v.arrived_at_ms / 1000.0, tz=UTC)
                    .astimezone(tz)
                    .strftime("%a at %-I:%M %p")
                )
                answer = f"No caregiver visits have been logged today yet. The most recent visit was on {last_day}."
            else:
                answer = "No caregiver or visitor arrivals have been recorded in the past 7 days."

        # Intent 4a: Walking speed, mobility, chair-rise, furniture support, trip hazards
        elif re.search(
            r"\b(walk|walking|gait|pace|speed|mobility|sit.?to.?stand|chair|lean|leaning|support|furniture|hazards?|trip|trips|rug)\b",
            q,
        ):
            hazard_alerts = [a for a in alerts if a.rule_type in ("trip_hazard", "kitchen_safety")]
            trends = await self.get_trends(home_id, days=14)
            mob = (trends or {}).get("mobility_summary", {})
            avg_speed = mob.get("avg_gait_speed_m_s")
            sts_count = int(mob.get("total_sit_to_stand") or 0)
            sts_sec = mob.get("avg_sit_to_stand_sec")
            lean_count = int(mob.get("total_support_leaning") or 0)
            if re.search(r"\b(hazards?|trip|trips|rug)\b", q):
                if hazard_alerts:
                    answer = (
                        f"{len(hazard_alerts)} proactive safety note{'s' if len(hazard_alerts) != 1 else ''} "
                        f"in the last 7 days: {hazard_alerts[0].message}"
                    )
                else:
                    answer = (
                        f"No trip-hazard or kitchen-safety alerts were flagged for {home.display_name} "
                        "over the past 7 days."
                    )
            elif avg_speed is not None or sts_count > 0 or lean_count > 0:
                pieces: list[str] = []
                if avg_speed is not None:
                    pieces.append(f"walking pace averaged {avg_speed:.2f} m/s")
                if sts_count > 0:
                    sts_txt = f"{sts_count} chair-rise transition{'s' if sts_count != 1 else ''}"
                    if sts_sec is not None:
                        sts_txt += f" (avg {sts_sec:.1f}s)"
                    pieces.append(sts_txt)
                if lean_count > 0:
                    pieces.append(
                        f"{lean_count} cautious leaning/support moment{'s' if lean_count != 1 else ''} noticed"
                    )
                answer = (
                    f"Over the last 14 days at {home.display_name}, passive pose tracking observed: "
                    f"{'; '.join(pieces)}."
                )
            else:
                answer = (
                    "HearthGuard hasn't collected enough walking or chair-rise bouts yet to estimate "
                    "a mobility baseline. As cameras observe normal room movement, walking pace and "
                    "sit-to-stand trends appear automatically in Trends."
                )
                confidence = "medium"

        # Intent 4b: Falls, safety flags, alerts, near-misses, this week
        elif re.search(
            r"\b(fall|fell|incident|alert|flag|flagged|worry|wrong|near.?miss|emergency|week)\b", q
        ):
            open_inc = [i for i in incidents if i.status == "OPEN"]
            if open_inc:
                inc = open_inc[0]
                frames = json.loads(inc.blurred_frames_json)
                attached_frame = frames[-1] if frames else latest_frame
                answer = (
                    f"Attention needed: there is an OPEN possible fall alert in the {inc.room_name} "
                    f"from {_fmt_time(inc.created_at_ms, tz)}. Please open Safety Alerts to review and respond."
                )
            elif incidents or alerts:
                latest_note = f" Latest: {alerts[0].message}" if alerts else ""
                answer = (
                    f"In the last 7 days, HearthGuard logged {len(incidents)} safety incident"
                    f"{'s' if len(incidents) != 1 else ''} (none currently open) and "
                    f"{len(alerts)} routine check-in alert{'s' if len(alerts) != 1 else ''}."
                    f"{latest_note}"
                )
                if incidents:
                    frames = json.loads(incidents[0].blurred_frames_json)
                    attached_frame = frames[-1] if frames else latest_frame
            else:
                answer = (
                    f"Nothing concerning was flagged at {home.display_name} over the past 7 days — "
                    "zero fall incidents and zero routine alerts."
                )
            cited_moments = [
                m for m in moments if m.get("category") in ("incident", "alert", "safety")
            ][:4]

        # Intent 5: Morning start / general day / rooms / default
        else:
            active_today = [
                r
                for r in today_tel
                if int(json.loads(r.payload_json).get("active_person_count") or 0) > 0
            ]
            if active_today:
                first_t = _fmt_time(active_today[0].timestamp_ms, tz)
                last_t = _fmt_time(active_today[-1].timestamp_ms, tz)
                rooms_seen = Counter(r.room_name for r in active_today)
                top = ", ".join(room for room, _ in rooms_seen.most_common(3))
                occ = state.occupancy_state if state else "HOME_OCCUPIED"
                occ_label = (
                    "Away / With Me mode is active"
                    if occ == "AWAY"
                    else "a visit is currently in progress"
                    if occ == "VISIT_ACTIVE"
                    else "normal at-home monitoring is active"
                )
                answer = (
                    f"Yes — activity at {home.display_name} started around {first_t} in the "
                    f"{active_today[0].room_name} and was last seen at {last_t} in the "
                    f"{active_today[-1].room_name}. Active rooms today: {top}. Right now, {occ_label}."
                )
                attached_frame = latest_frame
                cited_moments = moments[:4]
            else:
                last_room = state.last_known_room if state else None
                last_ms = state.last_human_activity_ms if state else None
                if last_ms:
                    last_str = (
                        datetime.fromtimestamp(last_ms / 1000.0, tz=UTC)
                        .astimezone(tz)
                        .strftime("%b %-d at %-I:%M %p")
                    )
                    answer = (
                        f"No movement has been observed yet today. The last recorded activity was on "
                        f"{last_str} in the {last_room or 'monitored rooms'}."
                    )
                else:
                    answer = (
                        f"No movement has been recorded for {home.display_name} yet today. "
                        "Once a connected camera detects motion, HearthGuard will build today's story automatically."
                    )
                confidence = "medium"

        return {
            "question": cleaned,
            "answer": answer,
            "grounding": grounding,
            "confidence": confidence,
            "cited_moments": cited_moments,
            "attached_frame_b64": attached_frame,
            "coverage_note": coverage_note,
            "suggested_followups": suggested,
            "disclaimer": GENERAL_WELLNESS_DISCLAIMER,
        }

    async def get_trends(
        self,
        home_id: str,
        *,
        days: int = 56,
    ) -> dict[str, Any] | None:
        """Compute Changes Over Time series + 8-Week Doctor's-Visit Summary."""
        clamped_days = max(7, min(90, days))
        now_ms = self._clock.now_ms()

        async with self._db.session() as session:
            home = await session.get(HomeRow, home_id)
            if home is None:
                return None
            tz = ZoneInfo(home.timezone)
            now_local = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC).astimezone(tz)
            end_day = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
            start_day = end_day - timedelta(days=clamped_days - 1)
            start_ms = int(start_day.timestamp() * 1000)

            digests = list(
                (
                    await session.execute(
                        select(DailyDigestRow)
                        .where(DailyDigestRow.home_id == home_id)
                        .order_by(DailyDigestRow.local_date.asc())
                    )
                ).scalars()
            )
            tel_rows = list(
                (
                    await session.execute(
                        select(TelemetryEventRow)
                        .where(
                            TelemetryEventRow.home_id == home_id,
                            TelemetryEventRow.timestamp_ms >= start_ms,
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
                            CaregiverVisitRow.arrived_at_ms >= start_ms,
                        )
                        .order_by(CaregiverVisitRow.arrived_at_ms.asc())
                    )
                ).scalars()
            )
            incidents = list(
                (
                    await session.execute(
                        select(IncidentRow)
                        .where(
                            IncidentRow.home_id == home_id,
                            IncidentRow.created_at_ms >= start_ms,
                        )
                        .order_by(IncidentRow.created_at_ms.desc())
                    )
                ).scalars()
            )
            alerts = list(
                (
                    await session.execute(
                        select(ActivityAlertRow)
                        .where(
                            ActivityAlertRow.home_id == home_id,
                            ActivityAlertRow.sent_at_ms >= start_ms,
                        )
                        .order_by(ActivityAlertRow.sent_at_ms.desc())
                    )
                ).scalars()
            )

        # Bucket telemetry by local date
        tel_by_date: dict[str, list[TelemetryEventRow]] = defaultdict(list)
        for r in tel_rows:
            dkey = (
                datetime.fromtimestamp(r.timestamp_ms / 1000.0, tz=UTC)
                .astimezone(tz)
                .strftime("%Y-%m-%d")
            )
            tel_by_date[dkey].append(r)

        digest_by_date = {d.local_date: json.loads(d.metrics_json) for d in digests}
        visits_by_date: Counter[str] = Counter()
        for v in visits:
            dkey = (
                datetime.fromtimestamp(v.arrived_at_ms / 1000.0, tz=UTC)
                .astimezone(tz)
                .strftime("%Y-%m-%d")
            )
            visits_by_date[dkey] += 1

        inc_by_date: Counter[str] = Counter()
        for inc in incidents:
            dkey = (
                datetime.fromtimestamp(inc.created_at_ms / 1000.0, tz=UTC)
                .astimezone(tz)
                .strftime("%Y-%m-%d")
            )
            inc_by_date[dkey] += 1

        daily_points: list[dict[str, Any]] = []
        for offset in range(clamped_days):
            day_dt = start_day + timedelta(days=offset)
            dkey = day_dt.strftime("%Y-%m-%d")
            d_tel = tel_by_date.get(dkey, [])
            d_metrics = digest_by_date.get(dkey, {})

            daytime_mins: list[int] = []
            night_rows: list[TelemetryEventRow] = []
            rooms_seen: set[str] = set()
            near_misses = 0
            gait_weighted_sum = 0.0
            gait_weight_total = 0
            cadence_vals: list[float] = []
            sts_count_day = 0
            sts_sec_sum = 0.0
            sts_sec_count = 0
            support_leaning_day = 0
            active_sec_day = 0.0

            for r in d_tel:
                payload = json.loads(r.payload_json)
                ev_dt = datetime.fromtimestamp(r.timestamp_ms / 1000.0, tz=UTC).astimezone(tz)
                if ev_dt.hour >= 22 or ev_dt.hour < 6:
                    night_rows.append(r)
                if int(payload.get("active_person_count") or 0) > 0:
                    rooms_seen.add(r.room_name)
                    if 5 <= ev_dt.hour <= 22:
                        daytime_mins.append(ev_dt.hour * 60 + ev_dt.minute)
                if r.event_type == TelemetryEventType.NEAR_MISS.value:
                    near_misses += 1
                if r.event_type == TelemetryEventType.MOBILITY_SNAPSHOT.value:
                    det = payload.get("details") or {}
                    gs = det.get("gait_speed_m_s")
                    gs_n = max(1, int(det.get("gait_samples") or 1))
                    if isinstance(gs, (int, float)) and gs > 0:
                        gait_weighted_sum += float(gs) * gs_n
                        gait_weight_total += gs_n
                    cad = det.get("cadence_spm")
                    if isinstance(cad, (int, float)) and cad > 0:
                        cadence_vals.append(float(cad))
                    sc = int(det.get("sit_to_stand_count") or 0)
                    sts_count_day += sc
                    sa = det.get("sit_to_stand_avg_sec")
                    if sc > 0 and isinstance(sa, (int, float)) and sa > 0:
                        sts_sec_sum += float(sa) * sc
                        sts_sec_count += sc
                    support_leaning_day += int(det.get("support_leaning_count") or 0)
                    active_sec_day += float(det.get("active_seconds") or 0.0)

            first_min: int | None = min(daytime_mins) if daytime_mins else None
            last_min: int | None = max(daytime_mins) if daytime_mins else None
            if first_min is None and isinstance(d_metrics.get("first_activity_ms"), int):
                f_dt = datetime.fromtimestamp(
                    d_metrics["first_activity_ms"] / 1000.0, tz=UTC
                ).astimezone(tz)
                first_min = f_dt.hour * 60 + f_dt.minute

            overnight_trips = max(
                len(_cluster_night_trips(night_rows)),
                int(d_metrics.get("overnight_trips") or d_metrics.get("night_bed_exits") or 0),
            )
            activity_events = max(
                len(daytime_mins),
                int(d_metrics.get("activity_event_count") or 0),
            )
            near_misses = max(near_misses, int(d_metrics.get("near_miss_count") or 0))
            inc_count = max(inc_by_date[dkey], int(d_metrics.get("incident_count") or 0))
            visit_count = max(visits_by_date[dkey], int(d_metrics.get("visit_count") or 0))
            avg_gait_day = (
                round(gait_weighted_sum / gait_weight_total, 2) if gait_weight_total > 0 else None
            )
            avg_cadence_day = (
                round(sum(cadence_vals) / len(cadence_vals), 1) if cadence_vals else None
            )
            avg_sts_day = round(sts_sec_sum / sts_sec_count, 2) if sts_sec_count > 0 else None

            daily_points.append(
                {
                    "local_date": dkey,
                    "label": _fmt_date_label(dkey),
                    "first_activity_min": first_min,
                    "last_activity_min": last_min,
                    "overnight_trips": overnight_trips,
                    "activity_events": activity_events,
                    "active_rooms": len(rooms_seen)
                    or len(d_metrics.get("room_activity_counts") or {}),
                    "near_misses": near_misses,
                    "incidents": inc_count,
                    "visits": visit_count,
                    "avg_gait_speed_m_s": avg_gait_day,
                    "cadence_spm": avg_cadence_day,
                    "sit_to_stand_count": sts_count_day,
                    "sit_to_stand_avg_sec": avg_sts_day,
                    "support_leaning_count": support_leaning_day,
                    "active_minutes": round(active_sec_day / 60.0, 1),
                }
            )

        # Compute baseline (first half) vs recent (last 7 days) drift for plain-language insights
        recent_slice = daily_points[-7:]
        baseline_slice = daily_points[:-7] or daily_points

        recent_starts = [
            p["first_activity_min"] for p in recent_slice if p["first_activity_min"] is not None
        ]
        base_starts = [
            p["first_activity_min"] for p in baseline_slice if p["first_activity_min"] is not None
        ]
        recent_avg_start = sum(recent_starts) / len(recent_starts) if recent_starts else None
        base_avg_start = sum(base_starts) / len(base_starts) if base_starts else None
        morning_drift_min = (
            round(recent_avg_start - base_avg_start)
            if recent_avg_start is not None and base_avg_start is not None
            else 0
        )

        recent_night_avg = sum(p["overnight_trips"] for p in recent_slice) / len(recent_slice)
        base_night_avg = sum(p["overnight_trips"] for p in baseline_slice) / len(baseline_slice)
        restless_nights = sum(1 for p in daily_points if p["overnight_trips"] >= 4)

        recent_act_avg = sum(p["activity_events"] for p in recent_slice) / len(recent_slice)
        base_act_avg = sum(p["activity_events"] for p in baseline_slice) / len(baseline_slice)

        # Passive pose mobility rollups
        all_gait = [
            float(p["avg_gait_speed_m_s"])
            for p in daily_points
            if p["avg_gait_speed_m_s"] is not None
        ]
        recent_gait = [
            float(p["avg_gait_speed_m_s"])
            for p in recent_slice
            if p["avg_gait_speed_m_s"] is not None
        ]
        base_gait = [
            float(p["avg_gait_speed_m_s"])
            for p in baseline_slice
            if p["avg_gait_speed_m_s"] is not None
        ]
        avg_gait_speed = round(sum(all_gait) / len(all_gait), 2) if all_gait else None
        recent_gait_avg = round(sum(recent_gait) / len(recent_gait), 2) if recent_gait else None
        base_gait_avg = round(sum(base_gait) / len(base_gait), 2) if base_gait else None
        gait_change_pct = (
            round(((recent_gait_avg - base_gait_avg) / base_gait_avg) * 100)
            if recent_gait_avg is not None and base_gait_avg is not None and base_gait_avg > 0
            else 0
        )

        all_cadence = [
            float(p["cadence_spm"]) for p in daily_points if p["cadence_spm"] is not None
        ]
        avg_cadence = round(sum(all_cadence) / len(all_cadence), 1) if all_cadence else None

        total_sts = sum(int(p["sit_to_stand_count"]) for p in daily_points)
        sts_avgs = [
            float(p["sit_to_stand_avg_sec"])
            for p in daily_points
            if p["sit_to_stand_avg_sec"] is not None
        ]
        avg_sts_sec = round(sum(sts_avgs) / len(sts_avgs), 2) if sts_avgs else None
        total_support_leaning = sum(int(p["support_leaning_count"]) for p in daily_points)
        recent_support_leaning = sum(int(p["support_leaning_count"]) for p in recent_slice)
        avg_active_minutes = round(
            sum(float(p["active_minutes"]) for p in daily_points) / max(1, len(daily_points)), 1
        )

        mobility_summary = {
            "avg_gait_speed_m_s": avg_gait_speed,
            "recent_gait_speed_m_s": recent_gait_avg,
            "baseline_gait_speed_m_s": base_gait_avg,
            "gait_change_pct": gait_change_pct,
            "avg_cadence_spm": avg_cadence,
            "total_sit_to_stand": total_sts,
            "avg_sit_to_stand_sec": avg_sts_sec,
            "total_support_leaning": total_support_leaning,
            "avg_active_minutes_per_day": avg_active_minutes,
        }

        total_near_misses = sum(p["near_misses"] for p in daily_points)
        total_incidents = sum(p["incidents"] for p in daily_points)
        total_visits = sum(p["visits"] for p in daily_points)
        days_with_data = sum(
            1
            for p in daily_points
            if p["activity_events"] > 0
            or p["overnight_trips"] > 0
            or p["visits"] > 0
            or p["avg_gait_speed_m_s"] is not None
        )

        observations: list[dict[str, Any]] = []
        if recent_avg_start is not None:
            if morning_drift_min >= 25:
                observations.append(
                    {
                        "id": "morning_drift",
                        "category": "Routine",
                        "severity": "noteworthy",
                        "title": "Mornings are starting later",
                        "summary": (
                            f"Morning activity averaged {_minutes_to_clock(recent_avg_start)} over "
                            f"the last 7 days — about {morning_drift_min} min later than earlier weeks."
                        ),
                    }
                )
            elif morning_drift_min <= -25:
                observations.append(
                    {
                        "id": "morning_drift",
                        "category": "Routine",
                        "severity": "steady",
                        "title": "Earlier morning starts",
                        "summary": (
                            f"Morning activity averaged {_minutes_to_clock(recent_avg_start)}, "
                            f"about {abs(morning_drift_min)} min earlier than prior weeks."
                        ),
                    }
                )
            else:
                observations.append(
                    {
                        "id": "morning_drift",
                        "category": "Routine",
                        "severity": "steady",
                        "title": "Morning routine is steady",
                        "summary": (
                            f"First daily activity has stayed consistent around "
                            f"{_minutes_to_clock(recent_avg_start)}."
                        ),
                    }
                )
        else:
            observations.append(
                {
                    "id": "morning_drift",
                    "category": "Routine",
                    "severity": "steady",
                    "title": "Learning usual morning rhythm",
                    "summary": (
                        "As cameras observe daily activity over the next several days, HearthGuard "
                        "will establish a personal morning baseline here."
                    ),
                }
            )

        if recent_night_avg >= max(2.0, base_night_avg + 1.0) or restless_nights >= 2:
            observations.append(
                {
                    "id": "night_activity",
                    "category": "Overnight",
                    "severity": "attention" if restless_nights >= 3 else "noteworthy",
                    "title": "More activity overnight",
                    "summary": (
                        f"Averaged {recent_night_avg:.1f} overnight trips/night recently "
                        f"({restless_nights} night{'s' if restless_nights != 1 else ''} with 4+ trips)."
                    ),
                }
            )
        else:
            observations.append(
                {
                    "id": "night_activity",
                    "category": "Overnight",
                    "severity": "steady",
                    "title": "Overnight activity looks calm",
                    "summary": (
                        f"Averaged {recent_night_avg:.1f} overnight trips/night across the last 7 days."
                    ),
                }
            )

        if base_act_avg >= 4.0 and recent_act_avg < base_act_avg * 0.72:
            pct = round((1.0 - recent_act_avg / base_act_avg) * 100)
            observations.append(
                {
                    "id": "daytime_movement",
                    "category": "Movement",
                    "severity": "noteworthy",
                    "title": "Less movement during the day",
                    "summary": (
                        f"Observed daytime room activity is roughly {pct}% lower than the prior "
                        f"period average ({recent_act_avg:.1f} vs. {base_act_avg:.1f} active moments/day)."
                    ),
                }
            )
        else:
            observations.append(
                {
                    "id": "daytime_movement",
                    "category": "Movement",
                    "severity": "steady",
                    "title": "Daytime movement is steady",
                    "summary": (
                        f"Observed {recent_act_avg:.1f} active moments per day over the last week "
                        f"across {days_with_data} active day{'s' if days_with_data != 1 else ''}."
                    ),
                }
            )

        # Phase 2 Pose Mobility Observations
        if recent_gait_avg is not None:
            if gait_change_pct <= -15:
                observations.append(
                    {
                        "id": "gait_pace",
                        "category": "Mobility",
                        "severity": "noteworthy",
                        "title": "Walking pace looks slower",
                        "summary": (
                            f"Recent walking pace averaged {recent_gait_avg:.2f} m/s "
                            f"({abs(gait_change_pct)}% slower than the earlier {base_gait_avg:.2f} m/s baseline)."
                        ),
                    }
                )
            else:
                observations.append(
                    {
                        "id": "gait_pace",
                        "category": "Mobility",
                        "severity": "steady",
                        "title": "Walking pace is steady",
                        "summary": (
                            f"Observed walking pace averaged {recent_gait_avg:.2f} m/s"
                            + (
                                f" with {total_sts} chair-rise transitions."
                                if total_sts > 0
                                else "."
                            )
                        ),
                    }
                )

        if recent_support_leaning >= 3:
            observations.append(
                {
                    "id": "support_leaning",
                    "category": "Mobility",
                    "severity": "attention" if recent_support_leaning >= 6 else "noteworthy",
                    "title": "Reaching or leaning for support",
                    "summary": (
                        f"Passive posture tracking noticed {recent_support_leaning} cautious "
                        "leaning/furniture-support moments over the last 7 days — worth mentioning "
                        "at a routine check-in."
                    ),
                }
            )

        if total_incidents > 0 or total_near_misses > 0:
            observations.append(
                {
                    "id": "safety_stability",
                    "category": "Safety",
                    "severity": "attention" if total_incidents > 0 else "noteworthy",
                    "title": "Balance & safety events worth discussing",
                    "summary": (
                        f"{total_incidents} possible fall alert{'s' if total_incidents != 1 else ''} and "
                        f"{total_near_misses} near-miss{'es' if total_near_misses != 1 else ''} "
                        f"recorded over the last {clamped_days} days."
                    ),
                }
            )
        else:
            observations.append(
                {
                    "id": "safety_stability",
                    "category": "Safety",
                    "severity": "steady",
                    "title": "No falls or near-misses recorded",
                    "summary": f"Zero fall alerts or near-miss events over the last {clamped_days} days.",
                }
            )

        # Build 8-Week Doctor's-Visit Summary brief
        period_label = f"{_fmt_date_label(daily_points[0]['local_date'])} - {_fmt_date_label(daily_points[-1]['local_date'])}"
        highlights: list[str] = [
            f"Average morning start: {_minutes_to_clock(recent_avg_start)}"
            + (
                f" ({'+' if morning_drift_min > 0 else ''}{morning_drift_min} min vs. earlier weeks)"
                if abs(morning_drift_min) >= 15
                else " (consistent across period)"
            )
            if recent_avg_start is not None
            else "Morning start baseline still being collected.",
            f"Overnight movement: {recent_night_avg:.1f} trips/night average ({restless_nights} restless night{'s' if restless_nights != 1 else ''} with 4+ trips).",
            f"Safety & stability: {total_incidents} fall alert{'s' if total_incidents != 1 else ''}, {total_near_misses} near-miss{'es' if total_near_misses != 1 else ''}.",
            f"Caregiver & visitor support: {total_visits} non-biometric visit{'s' if total_visits != 1 else ''} recorded.",
        ]
        if avg_gait_speed is not None or total_sts > 0 or total_support_leaning > 0:
            mob_bits: list[str] = []
            if avg_gait_speed is not None:
                mob_bits.append(f"walking pace avg {avg_gait_speed:.2f} m/s")
            if total_sts > 0:
                sts_str = f"{total_sts} chair-rise transitions"
                if avg_sts_sec is not None:
                    sts_str += f" (avg {avg_sts_sec:.1f}s)"
                mob_bits.append(sts_str)
            if total_support_leaning > 0:
                mob_bits.append(f"{total_support_leaning} cautious support/leaning moments")
            highlights.append(f"Passive pose mobility (CPU): {'; '.join(mob_bits)}.")

        doctor_summary = {
            "home_display_name": home.display_name,
            "period_days": clamped_days,
            "period_label": period_label,
            "generated_at_ms": now_ms,
            "headline": (f"{clamped_days}-day home routine & safety brief for {home.display_name}"),
            "highlights": highlights,
            "metrics": {
                "days_observed": days_with_data,
                "avg_morning_start_label": (
                    _minutes_to_clock(recent_avg_start) if recent_avg_start is not None else "—"
                ),
                "morning_drift_minutes": morning_drift_min,
                "avg_overnight_trips": round(recent_night_avg, 1),
                "restless_nights_count": restless_nights,
                "incident_count": total_incidents,
                "near_miss_count": total_near_misses,
                "caregiver_visit_count": total_visits,
                "avg_gait_speed_m_s": avg_gait_speed,
                "total_sit_to_stand": total_sts,
                "avg_sit_to_stand_sec": avg_sts_sec,
                "total_support_leaning": total_support_leaning,
            },
            "recent_notable_events": [
                {
                    "date": datetime.fromtimestamp(i.created_at_ms / 1000.0, tz=UTC)
                    .astimezone(tz)
                    .strftime("%b %-d, %-I:%M %p"),
                    "kind": "Safety Alert",
                    "summary": f"Possible fall in {i.room_name} ({i.status.replace('_', ' ').title()})",
                }
                for i in incidents[:5]
            ]
            + [
                {
                    "date": datetime.fromtimestamp(a.sent_at_ms / 1000.0, tz=UTC)
                    .astimezone(tz)
                    .strftime("%b %-d, %-I:%M %p"),
                    "kind": a.rule_type.replace("_", " ").title(),
                    "summary": a.message,
                }
                for a in alerts[:5]
            ],
            "disclaimer": GENERAL_WELLNESS_DISCLAIMER,
        }

        return {
            "home_id": home_id,
            "display_name": home.display_name,
            "days": clamped_days,
            "daily_points": daily_points,
            "mobility_summary": mobility_summary,
            "observations": observations,
            "doctor_summary": doctor_summary,
        }

    async def get_rpm_mobility(
        self,
        home_id: str,
        *,
        days: int = 28,
    ) -> dict[str, Any] | None:
        """Structured B2B RPM/RTM mobility & routine API payload (strictly zero-biometrics)."""
        trends = await self.get_trends(home_id, days=days)
        if trends is None:
            return None
        mob = trends["mobility_summary"]
        doc = trends["doctor_summary"]["metrics"]
        return {
            "home_id": home_id,
            "source": "hearthguard_pose_cpu",
            "privacy_mode": "video_only_zero_biometrics",
            "period_days": trends["days"],
            "period_label": trends["doctor_summary"]["period_label"],
            "summary": {
                "walking_speed_m_s": mob["avg_gait_speed_m_s"],
                "baseline_walking_speed_m_s": mob["baseline_gait_speed_m_s"],
                "walking_speed_change_pct": mob["gait_change_pct"],
                "cadence_spm": mob["avg_cadence_spm"],
                "sit_to_stand_count": mob["total_sit_to_stand"],
                "sit_to_stand_avg_sec": mob["avg_sit_to_stand_sec"],
                "support_leaning_events": mob["total_support_leaning"],
                "avg_active_minutes_per_day": mob["avg_active_minutes_per_day"],
                "avg_overnight_trips": doc["avg_overnight_trips"],
                "caregiver_visits_count": doc["caregiver_visit_count"],
                "fall_incidents_count": doc["incident_count"],
                "near_miss_count": doc["near_miss_count"],
            },
            "daily_measurements": [
                {
                    "date": p["local_date"],
                    "walking_speed_m_s": p["avg_gait_speed_m_s"],
                    "cadence_spm": p["cadence_spm"],
                    "sit_to_stand_count": p["sit_to_stand_count"],
                    "sit_to_stand_avg_sec": p["sit_to_stand_avg_sec"],
                    "support_leaning_events": p["support_leaning_count"],
                    "active_minutes": p["active_minutes"],
                    "overnight_trips": p["overnight_trips"],
                    "caregiver_visits": p["visits"],
                }
                for p in trends["daily_points"]
            ],
            "disclaimer": GENERAL_WELLNESS_DISCLAIMER,
        }
