"""Owner-controlled system-wide video reprocessing & re-summarization service.

Core invariants:
- Dry-Run Diff -> Promote workflow: stages candidate telemetry, chunk summaries, visits, and
  daily digest previews without touching live tables until explicitly promoted (or committed).
- Strictly silent: NEVER dispatches Twilio SMS/Voice incident alerts or re-sends nightly digests
  (preserves `DailyDigestRow.notified_at_ms` and `delivered_channels_json`).
- Protects human-audited data: NEVER deletes or mutates acknowledged `incidents`,
  `escalation_attempts`, `media_audit_logs`, or `false_alarm_samples`.
- Zero raw video persistence: replays on-demand video-only clips in memory and discards raw bytes.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from hearthguard_backend.digest import (
    DailyDigestService,
    DigestTelemetrySample,
    DigestVisitSample,
    build_daily_digest_content,
)
from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.config import DetectionThresholds
from hearthguard_core.db.models import (
    ActivityAlertRow,
    AnalyzedMediaChunkRow,
    CameraRow,
    CaregiverScheduleRow,
    CaregiverVisitRow,
    DailyDigestRow,
    DeadManHeartbeatRow,
    HomeRow,
    IncidentRow,
    ReprocessRunItemRow,
    ReprocessRunRow,
    RingAccountRow,
    TelemetryEventRow,
    VisionJobRow,
)
from hearthguard_core.db.queue import JOB_PRIORITY_BACKFILL, DurableJobQueue
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import HomeOccupancyState, TelemetryEvent, TelemetryEventType
from hearthguard_core.versions import get_summary_pipeline_version, get_vision_pipeline_version

logger = structlog.get_logger(__name__)

ReprocessMode = Literal["full_vision", "resummarize_only"]
ReprocessApplyMode = Literal["dry_run", "commit"]
MAX_REPROCESS_DAYS = 14
FALSE_ALARM_MATCH_WINDOW_MS = 180_000


@dataclass(frozen=True)
class ReprocessedChunkUpdate:
    """Updated per-chunk analysis metadata produced during isolated vision replay."""

    external_chunk_key: str
    camera_id: str
    source_kind: str
    status: str
    chunk_started_at_ms: int | None
    chunk_ended_at_ms: int | None
    frames_analyzed: int
    frames_with_person: int
    persons_detected_max: int
    avg_inference_ms: float
    final_camera_state: str
    incident_triggered: bool
    detection_summary: str
    events_list: list[str]
    error_message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "external_chunk_key": self.external_chunk_key,
            "camera_id": self.camera_id,
            "source_kind": self.source_kind,
            "status": self.status,
            "chunk_started_at_ms": self.chunk_started_at_ms,
            "chunk_ended_at_ms": self.chunk_ended_at_ms,
            "frames_analyzed": self.frames_analyzed,
            "frames_with_person": self.frames_with_person,
            "persons_detected_max": self.persons_detected_max,
            "avg_inference_ms": round(self.avg_inference_ms, 2),
            "final_camera_state": self.final_camera_state,
            "incident_triggered": self.incident_triggered,
            "detection_summary": self.detection_summary,
            "events_list": list(self.events_list),
            "error_message": self.error_message,
        }


def expand_date_range(date_start: str, date_end: str) -> list[str]:
    """Validate and expand an inclusive YYYY-MM-DD range (capped at MAX_REPROCESS_DAYS)."""
    try:
        start_dt = datetime.strptime(date_start.strip(), "%Y-%m-%d")
        end_dt = datetime.strptime(date_end.strip(), "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("Dates must be formatted as YYYY-MM-DD") from exc
    if end_dt < start_dt:
        raise ValueError("date_end must be on or after date_start")
    total_days = (end_dt - start_dt).days + 1
    if total_days > MAX_REPROCESS_DAYS:
        raise ValueError(f"Reprocess window cannot exceed {MAX_REPROCESS_DAYS} days per run")
    return [(start_dt + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(total_days)]


def home_day_bounds_ms(local_date: str, timezone_name: str, now_ms: int) -> tuple[int, int]:
    """Return `[start_ms, end_ms]` for a home's local calendar date, clamped to `now_ms` for today."""
    tz = ZoneInfo(timezone_name)
    day_dt = datetime.strptime(local_date, "%Y-%m-%d").replace(tzinfo=tz)
    now_local = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC).astimezone(tz)
    start_ms = int(day_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    end_ms = int((day_dt + timedelta(days=1)).timestamp() * 1000) - 1
    if local_date == now_local.strftime("%Y-%m-%d"):
        end_ms = min(end_ms, now_ms)
    return start_ms, max(start_ms, end_ms)


def _extract_mobility_metrics(samples: Sequence[DigestTelemetrySample]) -> dict[str, Any]:
    gait_speeds: list[float] = []
    sit_to_stand_count = 0
    support_leaning_count = 0
    for s in samples:
        if s.event_type != TelemetryEventType.MOBILITY_SNAPSHOT.value:
            continue
        raw_speed = s.details.get("avg_gait_speed_m_s") or s.details.get("gait_speed_m_s")
        if isinstance(raw_speed, (int, float)) and raw_speed > 0:
            gait_speeds.append(float(raw_speed))
        sts = s.details.get("sit_to_stand_count")
        if isinstance(sts, (int, float)):
            sit_to_stand_count += int(sts)
        lean = s.details.get("support_leaning_count")
        if isinstance(lean, (int, float)):
            support_leaning_count += int(lean)
    avg_speed = round(sum(gait_speeds) / len(gait_speeds), 3) if gait_speeds else None
    return {
        "avg_gait_speed_m_s": avg_speed,
        "sit_to_stand_count": sit_to_stand_count,
        "support_leaning_count": support_leaning_count,
    }


def _derive_visits_from_telemetry(
    *,
    samples: Sequence[DigestTelemetrySample],
    schedules: Sequence[CaregiverScheduleRow],
    tz: ZoneInfo,
) -> list[dict[str, Any]]:
    """Pure in-memory non-biometric caregiver visit reconstruction from HOME_OCCUPANCY_CHANGED events."""
    visits: list[dict[str, Any]] = []
    active: dict[str, Any] | None = None

    for s in sorted(samples, key=lambda x: x.timestamp_ms):
        if s.event_type != TelemetryEventType.HOME_OCCUPANCY_CHANGED.value:
            continue
        to_state = str(s.details.get("to") or "")
        if to_state == HomeOccupancyState.VISIT_ACTIVE.value:
            peak = max(
                2, int(s.details.get("peak_concurrent_persons") or s.active_person_count or 2)
            )
            if active is not None:
                active["peak_concurrent_persons"] = max(
                    int(active["peak_concurrent_persons"]), peak
                )
                continue
            local_dt = datetime.fromtimestamp(s.timestamp_ms / 1000.0, tz=UTC).astimezone(tz)
            weekday = local_dt.weekday()
            matched_schedule_id: str | None = None
            for sched in schedules:
                if not sched.enabled:
                    continue
                days: list[int] = json.loads(sched.days_of_week_json)
                if weekday not in days:
                    continue
                sh, sm = (int(p) for p in sched.start_local_hhmm.split(":"))
                eh, em = (int(p) for p in sched.end_local_hhmm.split(":"))
                start_ms = int(
                    local_dt.replace(hour=sh, minute=sm, second=0, microsecond=0).timestamp() * 1000
                )
                end_ms = int(
                    local_dt.replace(hour=eh, minute=em, second=0, microsecond=0).timestamp() * 1000
                )
                if (start_ms - 45 * 60_000) <= s.timestamp_ms <= end_ms:
                    matched_schedule_id = sched.schedule_id
                    break
            active = {
                "schedule_id": matched_schedule_id,
                "arrived_at_ms": s.timestamp_ms,
                "departed_at_ms": None,
                "peak_concurrent_persons": peak,
                "status": "ACTIVE",
                "notes": None,
            }
            visits.append(active)
        elif active is not None and to_state and to_state != HomeOccupancyState.VISIT_ACTIVE.value:
            dep_ms = max(int(active["arrived_at_ms"]), s.timestamp_ms)
            dur_min = (dep_ms - int(active["arrived_at_ms"])) / 60_000.0
            active["departed_at_ms"] = dep_ms
            active["status"] = "COMPLETED"
            sched_id = active["schedule_id"]
            if sched_id is not None:
                matched_sched = next((sc for sc in schedules if sc.schedule_id == sched_id), None)
                if matched_sched is not None and dur_min < matched_sched.min_duration_minutes:
                    active["status"] = "SHORT"
                    active["notes"] = (
                        f"Visit lasted {dur_min:.0f} min (expected >= "
                        f"{matched_sched.min_duration_minutes} min for '{matched_sched.label}')."
                    )
            active = None
    return visits


def _evaluate_incident_regression(
    *,
    existing_incidents: Sequence[IncidentRow],
    candidate_events: Sequence[TelemetryEvent],
) -> dict[str, Any]:
    """Compare candidate vision incident triggers against existing human-audited incidents."""
    candidate_triggers = [
        ev for ev in candidate_events if ev.event_type == TelemetryEventType.INCIDENT_TRIGGERED
    ]
    prior_false_alarms = [inc for inc in existing_incidents if inc.status == "FALSE_ALARM"]
    still_triggered_fa = 0
    matched_candidate_ids: set[str] = set()

    for inc in prior_false_alarms:
        hit = next(
            (
                ev
                for ev in candidate_triggers
                if ev.camera_id == inc.camera_id
                and abs(ev.timestamp_ms - inc.created_at_ms) <= FALSE_ALARM_MATCH_WINDOW_MS
            ),
            None,
        )
        if hit is not None:
            still_triggered_fa += 1
            matched_candidate_ids.add(hit.event_id)

    for inc in existing_incidents:
        if inc.status == "FALSE_ALARM":
            continue
        for ev in candidate_triggers:
            if (
                ev.camera_id == inc.camera_id
                and abs(ev.timestamp_ms - inc.created_at_ms) <= FALSE_ALARM_MATCH_WINDOW_MS
            ):
                matched_candidate_ids.add(ev.event_id)

    new_unmatched = [ev for ev in candidate_triggers if ev.event_id not in matched_candidate_ids]
    return {
        "prior_false_alarms": len(prior_false_alarms),
        "still_triggered_false_alarms": still_triggered_fa,
        "suppressed_false_alarms": max(0, len(prior_false_alarms) - still_triggered_fa),
        "candidate_incident_triggers": len(candidate_triggers),
        "new_unmatched_candidate_incidents": len(new_unmatched),
    }


def _build_metrics_snapshot(
    *,
    telemetry_count: int,
    digest_summary_text: str,
    digest_metrics: dict[str, Any],
    mobility: dict[str, Any],
    existing_incidents: Sequence[IncidentRow],
    candidate_incident_count: int,
    pipeline_versions: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "telemetry_event_count": telemetry_count,
        "activity_event_count": int(digest_metrics.get("activity_event_count") or 0),
        "overnight_trips": int(digest_metrics.get("overnight_trips") or 0),
        "night_bed_exits": int(digest_metrics.get("night_bed_exits") or 0),
        "visit_count": int(digest_metrics.get("visit_count") or 0),
        "near_miss_count": int(digest_metrics.get("near_miss_count") or 0),
        "existing_incident_count": len(existing_incidents),
        "false_alarm_count": sum(1 for i in existing_incidents if i.status == "FALSE_ALARM"),
        "candidate_incident_count": candidate_incident_count,
        "avg_gait_speed_m_s": mobility.get("avg_gait_speed_m_s"),
        "sit_to_stand_count": int(mobility.get("sit_to_stand_count") or 0),
        "support_leaning_count": int(mobility.get("support_leaning_count") or 0),
        "room_activity_counts": digest_metrics.get("room_activity_counts", {}),
        "digest_narrative": str(digest_metrics.get("narrative") or ""),
        "digest_summary_text": digest_summary_text,
        "pipeline_versions_present": pipeline_versions or [],
    }


def _compute_metrics_diff(
    before: dict[str, Any],
    after: dict[str, Any],
    regression: dict[str, Any],
) -> dict[str, Any]:
    b_gait = before.get("avg_gait_speed_m_s")
    a_gait = after.get("avg_gait_speed_m_s")
    gait_delta = (
        round(float(a_gait) - float(b_gait), 3)
        if isinstance(b_gait, (int, float)) and isinstance(a_gait, (int, float))
        else None
    )
    return {
        "telemetry_event_delta": int(after["telemetry_event_count"])
        - int(before["telemetry_event_count"]),
        "activity_event_delta": int(after["activity_event_count"])
        - int(before["activity_event_count"]),
        "overnight_trips_delta": int(after["overnight_trips"]) - int(before["overnight_trips"]),
        "visit_delta": int(after["visit_count"]) - int(before["visit_count"]),
        "near_miss_delta": int(after["near_miss_count"]) - int(before["near_miss_count"]),
        "sit_to_stand_delta": int(after["sit_to_stand_count"]) - int(before["sit_to_stand_count"]),
        "support_leaning_delta": int(after["support_leaning_count"])
        - int(before["support_leaning_count"]),
        "gait_speed_delta_m_s": gait_delta,
        "digest_changed": before["digest_summary_text"] != after["digest_summary_text"],
        "narrative_changed": before["digest_narrative"] != after["digest_narrative"],
        **regression,
    }


class ReprocessService:
    """Coordinates system-wide Dry-Run Diff -> Promote reprocessing across homes and days."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        digest_service: DailyDigestService,
        clock: Clock | None = None,
    ) -> None:
        self._db = db
        self._queue = DurableJobQueue(is_postgres=db.is_postgres)
        self._digest = digest_service
        self._clock: Clock = clock or SystemClock()

    async def get_overview(self) -> dict[str, Any]:
        """Return platform pipeline versions, stale data counts, worker health, and home eligibility."""
        now_ms = self._clock.now_ms()
        now_utc = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC)
        today_utc = now_utc.strftime("%Y-%m-%d")
        yesterday_utc = (now_utc - timedelta(days=1)).strftime("%Y-%m-%d")
        two_days_ago_ms = now_ms - 2 * 86_400_000
        vision_ver = get_vision_pipeline_version()
        summary_ver = get_summary_pipeline_version()

        async with self._db.session() as session:
            homes = list(
                (
                    await session.execute(select(HomeRow).order_by(HomeRow.display_name.asc()))
                ).scalars()
            )
            cameras = list((await session.execute(select(CameraRow))).scalars())
            active_ring_home_ids = set(
                (
                    await session.execute(
                        select(RingAccountRow.home_id).where(RingAccountRow.auth_status == "ACTIVE")
                    )
                ).scalars()
            )
            recent_chunks = list(
                (
                    await session.execute(
                        select(AnalyzedMediaChunkRow).where(
                            AnalyzedMediaChunkRow.created_at_ms >= two_days_ago_ms
                        )
                    )
                ).scalars()
            )
            recent_digests = list(
                (
                    await session.execute(
                        select(DailyDigestRow).where(DailyDigestRow.local_date >= yesterday_utc)
                    )
                ).scalars()
            )
            vis_hb = await session.get(DeadManHeartbeatRow, "hearthguard-vision")
            live_pending = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(VisionJobRow)
                        .where(
                            VisionJobRow.status == "PENDING",
                            VisionJobRow.priority < JOB_PRIORITY_BACKFILL,
                        )
                    )
                ).scalar_one()
            )
            backfill_pending = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(VisionJobRow)
                        .where(
                            VisionJobRow.status == "PENDING",
                            VisionJobRow.priority >= JOB_PRIORITY_BACKFILL,
                        )
                    )
                ).scalar_one()
            )
            processing_jobs = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(VisionJobRow)
                        .where(VisionJobRow.status == "PROCESSING")
                    )
                ).scalar_one()
            )

        chunk_ver_counts: Counter[str] = Counter()
        chunks_by_home: Counter[str] = Counter()
        stale_chunks_by_home: Counter[str] = Counter()
        for ch in recent_chunks:
            ver_label = ch.pipeline_version or "legacy/unversioned"
            chunk_ver_counts[ver_label] += 1
            chunks_by_home[ch.home_id] += 1
            if ch.pipeline_version != vision_ver:
                stale_chunks_by_home[ch.home_id] += 1

        digest_ver_counts: Counter[str] = Counter()
        stale_digests = 0
        for dg in recent_digests:
            ver_label = dg.pipeline_version or "legacy/unversioned"
            digest_ver_counts[ver_label] += 1
            if dg.pipeline_version != summary_ver:
                stale_digests += 1

        cams_by_home: dict[str, list[CameraRow]] = {}
        for cam in cameras:
            cams_by_home.setdefault(cam.home_id, []).append(cam)

        home_items: list[dict[str, Any]] = []
        for h in homes:
            h_cams = cams_by_home.get(h.home_id, [])
            thresholds = (
                DetectionThresholds.model_validate_json(h.thresholds_json)
                if h.thresholds_json.strip() not in ("", "{}")
                else DetectionThresholds()
            )
            rec_cams = sum(
                1 for c in h_cams if c.recording_access_enabled and c.ring_account_id is not None
            )
            home_items.append(
                {
                    "home_id": h.home_id,
                    "display_name": h.display_name,
                    "org_id": h.org_id,
                    "timezone": h.timezone,
                    "camera_count": len(h_cams),
                    "recording_camera_count": rec_cams,
                    "ring_linked": h.home_id in active_ring_home_ids,
                    "vlm_enabled": thresholds.vlm_enabled,
                    "scene_hazards_enabled": thresholds.scene_hazards_enabled,
                    "chunks_last_2d": chunks_by_home.get(h.home_id, 0),
                    "stale_chunks_last_2d": stale_chunks_by_home.get(h.home_id, 0),
                }
            )

        hb_details = json.loads(vis_hb.details_json) if (vis_hb and vis_hb.details_json) else {}
        hb_age = (
            round((now_ms - vis_hb.last_heartbeat_ms) / 1000.0, 1)
            if (vis_hb is not None and vis_hb.last_heartbeat_ms > 0)
            else None
        )
        worker_online = hb_age is not None and hb_age <= 60.0

        return {
            "vision_pipeline_version": vision_ver,
            "summary_pipeline_version": summary_ver,
            "default_date_start": yesterday_utc,
            "default_date_end": today_utc,
            "worker_health": {
                "service_name": "hearthguard-vision",
                "online": worker_online,
                "age_sec": hb_age,
                "model_name": hb_details.get("model_name"),
                "details": hb_details,
            },
            "queue_depth": {
                "live_pending": live_pending,
                "backfill_pending": backfill_pending,
                "processing": processing_jobs,
            },
            "version_breakdown": {
                "chunks_last_2d_total": len(recent_chunks),
                "chunks_stale_count": sum(stale_chunks_by_home.values()),
                "chunks_by_version": dict(chunk_ver_counts),
                "digests_last_2d_total": len(recent_digests),
                "digests_stale_count": stale_digests,
                "digests_by_version": dict(digest_ver_counts),
            },
            "homes": home_items,
        }

    async def create_run(
        self,
        *,
        initiated_by_email: str,
        mode: ReprocessMode = "full_vision",
        apply_mode: ReprocessApplyMode = "dry_run",
        date_start: str | None = None,
        date_end: str | None = None,
        home_ids: list[str] | None = None,
        respect_vlm_opt_in: bool = True,
    ) -> dict[str, Any]:
        """Create a system-wide or scoped reprocess run (defaults to yesterday..today, dry_run)."""
        now_ms = self._clock.now_ms()
        now_utc = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC)
        resolved_end = (date_end or now_utc.strftime("%Y-%m-%d")).strip()
        resolved_start = (date_start or (now_utc - timedelta(days=1)).strftime("%Y-%m-%d")).strip()
        dates = expand_date_range(resolved_start, resolved_end)

        vision_ver = get_vision_pipeline_version()
        summary_ver = get_summary_pipeline_version()
        cleaned_home_ids = [h.strip() for h in (home_ids or []) if h.strip()]
        scope = "selected_homes" if cleaned_home_ids else "all_homes"

        async with self._db.session() as session, session.begin():
            if cleaned_home_ids:
                homes = list(
                    (
                        await session.execute(
                            select(HomeRow)
                            .where(HomeRow.home_id.in_(cleaned_home_ids))
                            .order_by(HomeRow.display_name.asc())
                        )
                    ).scalars()
                )
            else:
                homes = list(
                    (
                        await session.execute(select(HomeRow).order_by(HomeRow.display_name.asc()))
                    ).scalars()
                )
            if not homes:
                raise ValueError("No matching homes found to reprocess")

            run_id = str(uuid4())
            item_rows: list[ReprocessRunItemRow] = []
            for h in homes:
                thresholds = (
                    DetectionThresholds.model_validate_json(h.thresholds_json)
                    if h.thresholds_json.strip() not in ("", "{}")
                    else DetectionThresholds()
                )
                for local_date in dates:
                    w_start, w_end = home_day_bounds_ms(local_date, h.timezone, now_ms)
                    item_rows.append(
                        ReprocessRunItemRow(
                            item_id=str(uuid4()),
                            run_id=run_id,
                            home_id=h.home_id,
                            local_date=local_date,
                            window_start_ms=w_start,
                            window_end_ms=w_end,
                            status="PENDING",
                            vlm_opted_in=bool(thresholds.vlm_enabled and respect_vlm_opt_in),
                            created_at_ms=now_ms,
                        )
                    )

            run = ReprocessRunRow(
                run_id=run_id,
                initiated_by_email=initiated_by_email,
                mode=mode,
                apply_mode=apply_mode,
                target_scope=scope,
                target_home_ids_json=json.dumps([h.home_id for h in homes]),
                date_start=resolved_start,
                date_end=resolved_end,
                respect_vlm_opt_in=respect_vlm_opt_in,
                target_vision_version=vision_ver,
                target_summary_version=summary_ver,
                status="QUEUED",
                items_total=len(item_rows),
                created_at_ms=now_ms,
            )
            session.add(run)
            await session.flush()
            for item in item_rows:
                session.add(item)
            await session.flush()

            if mode == "full_vision":
                for item in item_rows:
                    await self._queue.enqueue_job(
                        session,
                        home_id=item.home_id,
                        camera_id=f"reprocess:{item.local_date}",
                        job_type="reprocess_home_day",
                        priority=JOB_PRIORITY_BACKFILL,
                        payload={
                            "run_id": run_id,
                            "item_id": item.item_id,
                            "home_id": item.home_id,
                            "local_date": item.local_date,
                            "window_start_ms": item.window_start_ms,
                            "window_end_ms": item.window_end_ms,
                            "apply_mode": apply_mode,
                            "respect_vlm_opt_in": respect_vlm_opt_in,
                        },
                        now_ms=now_ms,
                    )

        if mode == "resummarize_only":
            await self.execute_resummarize_run(run_id)

        detail = await self.get_run_detail(run_id)
        assert detail is not None
        return detail

    async def execute_resummarize_run(self, run_id: str) -> None:
        """Execute a fast `resummarize_only` run directly over existing telemetry_events."""
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            run = await session.get(ReprocessRunRow, run_id)
            if run is None or run.status == "CANCELLED":
                return
            run.status = "RUNNING"
            run.started_at_ms = run.started_at_ms or now_ms
            item_ids = list(
                (
                    await session.execute(
                        select(ReprocessRunItemRow.item_id)
                        .where(
                            ReprocessRunItemRow.run_id == run_id,
                            ReprocessRunItemRow.status == "PENDING",
                        )
                        .order_by(ReprocessRunItemRow.local_date.asc())
                    )
                ).scalars()
            )

        for item_id in item_ids:
            await self._execute_resummarize_item(run_id, item_id)

        await self._recompute_run_aggregates(run_id)

    async def _execute_resummarize_item(self, run_id: str, item_id: str) -> None:
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            run = await session.get(ReprocessRunRow, run_id)
            item = await session.get(ReprocessRunItemRow, item_id)
            if run is None or item is None or run.status == "CANCELLED":
                return
            home = await session.get(HomeRow, item.home_id)
            if home is None:
                item.status = "FAILED"
                item.error_message = "Home no longer exists"
                item.completed_at_ms = now_ms
                return

            tz = ZoneInfo(home.timezone)
            (
                before,
                tel_rows,
                existing_visits,
                existing_incidents,
                alerts,
                cameras,
                schedules,
            ) = await self._load_home_day_state(
                session,
                home=home,
                local_date=item.local_date,
                window_start_ms=item.window_start_ms,
                window_end_ms=item.window_end_ms,
            )
            tel_samples = self._telemetry_rows_to_samples(tel_rows)
            derived_visits = _derive_visits_from_telemetry(
                samples=tel_samples, schedules=schedules, tz=tz
            )
            use_derived_visits = bool(derived_visits)
            visit_samples = (
                [
                    DigestVisitSample(
                        arrived_at_ms=int(v["arrived_at_ms"]),
                        departed_at_ms=(
                            int(v["departed_at_ms"]) if v["departed_at_ms"] is not None else None
                        ),
                        status=str(v["status"]),
                        notes=str(v["notes"]) if v["notes"] else None,
                    )
                    for v in derived_visits
                ]
                if use_derived_visits
                else [
                    DigestVisitSample(
                        arrived_at_ms=v.arrived_at_ms,
                        departed_at_ms=v.departed_at_ms,
                        status=v.status,
                        notes=v.notes,
                    )
                    for v in existing_visits
                ]
            )
            summary_text, digest_metrics = build_daily_digest_content(
                home_display_name=home.display_name,
                local_date=item.local_date,
                tz=tz,
                telemetry_samples=tel_samples,
                visits=visit_samples,
                incident_count=len(existing_incidents),
                alert_count=len(alerts),
                cameras=cameras,
            )
            mobility = _extract_mobility_metrics(tel_samples)
            after = _build_metrics_snapshot(
                telemetry_count=len(tel_rows),
                digest_summary_text=summary_text,
                digest_metrics=digest_metrics,
                mobility=mobility,
                existing_incidents=existing_incidents,
                candidate_incident_count=len(existing_incidents),
                pipeline_versions=[run.target_summary_version],
            )
            regression = {
                "prior_false_alarms": sum(
                    1 for i in existing_incidents if i.status == "FALSE_ALARM"
                ),
                "still_triggered_false_alarms": sum(
                    1 for i in existing_incidents if i.status == "FALSE_ALARM"
                ),
                "suppressed_false_alarms": 0,
                "candidate_incident_triggers": len(existing_incidents),
                "new_unmatched_candidate_incidents": 0,
            }
            diff = _compute_metrics_diff(before, after, regression)
            staged = {
                "mode": "resummarize_only",
                "replace_telemetry": False,
                "replace_visits": use_derived_visits,
                "visits": derived_visits,
                "digest_summary_text": summary_text,
                "digest_metrics": digest_metrics,
            }
            item.before_metrics_json = json.dumps(before)
            item.after_metrics_json = json.dumps(after)
            item.diff_json = json.dumps(diff)
            item.staged_payload_json = json.dumps(staged)
            item.completed_at_ms = now_ms
            item.status = "COMPLETED"

            if run.apply_mode == "commit":
                await self._commit_item_in_session(session, run=run, item=item, now_ms=now_ms)

    async def finalize_vision_item(
        self,
        *,
        run_id: str,
        item_id: str,
        emitted_events: Sequence[TelemetryEvent],
        chunk_updates: Sequence[ReprocessedChunkUpdate],
        clips_found: int,
        clips_processed: int,
        clips_skipped_no_media: int,
        frames_analyzed: int,
        inference_cpu_ms: int,
        egress_mb: float,
        vlm_calls: int,
    ) -> dict[str, Any]:
        """Stage Dry-Run diff from isolated vision replay and optionally auto-commit if `commit`."""
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            run = await session.get(ReprocessRunRow, run_id)
            item = await session.get(ReprocessRunItemRow, item_id)
            if run is None or item is None:
                raise KeyError(f"Reprocess item {item_id} not found")
            if run.status == "CANCELLED":
                item.status = "CANCELLED"
                item.completed_at_ms = now_ms
                await session.flush()
                return {"status": "CANCELLED"}

            home = await session.get(HomeRow, item.home_id)
            if home is None:
                item.status = "FAILED"
                item.error_message = "Home no longer exists"
                item.completed_at_ms = now_ms
                await session.flush()
                return {"status": "FAILED"}

            tz = ZoneInfo(home.timezone)
            (
                before,
                _old_tel,
                existing_visits,
                existing_incidents,
                alerts,
                cameras,
                schedules,
            ) = await self._load_home_day_state(
                session,
                home=home,
                local_date=item.local_date,
                window_start_ms=item.window_start_ms,
                window_end_ms=item.window_end_ms,
            )
            tel_samples = [
                DigestTelemetrySample(
                    timestamp_ms=ev.timestamp_ms,
                    room_name=ev.room_name,
                    event_type=ev.event_type.value,
                    active_person_count=ev.active_person_count,
                    details=dict(ev.details),
                )
                for ev in emitted_events
            ]
            derived_visits = _derive_visits_from_telemetry(
                samples=tel_samples, schedules=schedules, tz=tz
            )
            use_derived_visits = bool(derived_visits)
            visit_samples = (
                [
                    DigestVisitSample(
                        arrived_at_ms=int(v["arrived_at_ms"]),
                        departed_at_ms=(
                            int(v["departed_at_ms"]) if v["departed_at_ms"] is not None else None
                        ),
                        status=str(v["status"]),
                        notes=str(v["notes"]) if v["notes"] else None,
                    )
                    for v in derived_visits
                ]
                if use_derived_visits
                else [
                    DigestVisitSample(
                        arrived_at_ms=v.arrived_at_ms,
                        departed_at_ms=v.departed_at_ms,
                        status=v.status,
                        notes=v.notes,
                    )
                    for v in existing_visits
                ]
            )
            summary_text, digest_metrics = build_daily_digest_content(
                home_display_name=home.display_name,
                local_date=item.local_date,
                tz=tz,
                telemetry_samples=tel_samples,
                visits=visit_samples,
                incident_count=len(existing_incidents),
                alert_count=len(alerts),
                cameras=cameras,
            )
            mobility = _extract_mobility_metrics(tel_samples)
            regression = _evaluate_incident_regression(
                existing_incidents=existing_incidents,
                candidate_events=emitted_events,
            )
            after = _build_metrics_snapshot(
                telemetry_count=len(emitted_events),
                digest_summary_text=summary_text,
                digest_metrics=digest_metrics,
                mobility=mobility,
                existing_incidents=existing_incidents,
                candidate_incident_count=int(regression["candidate_incident_triggers"]),
                pipeline_versions=[run.target_vision_version],
            )
            diff = _compute_metrics_diff(before, after, regression)

            # Strip any frame b64 blobs from staged telemetry to keep DB rows compact & privacy-safe
            staged_events: list[dict[str, Any]] = []
            for ev in emitted_events:
                dumped = ev.model_dump(mode="json")
                dumped["blurred_frame_b64"] = None
                dumped["blurred_frames_b64"] = []
                staged_events.append(dumped)

            staged = {
                "mode": "full_vision",
                "replace_telemetry": clips_processed > 0,
                "replace_visits": use_derived_visits,
                "events": staged_events,
                "chunk_updates": [cu.to_dict() for cu in chunk_updates],
                "visits": derived_visits,
                "digest_summary_text": summary_text,
                "digest_metrics": digest_metrics,
                "incident_regression": regression,
            }

            item.clips_found = clips_found
            item.clips_processed = clips_processed
            item.clips_skipped_no_media = clips_skipped_no_media
            item.frames_analyzed = frames_analyzed
            item.inference_cpu_ms = inference_cpu_ms
            item.egress_mb = round(egress_mb, 4)
            item.vlm_calls = vlm_calls
            item.before_metrics_json = json.dumps(before)
            item.after_metrics_json = json.dumps(after)
            item.diff_json = json.dumps(diff)
            item.staged_payload_json = json.dumps(staged)
            item.completed_at_ms = now_ms
            item.status = "COMPLETED"

            if run.apply_mode == "commit":
                await self._commit_item_in_session(session, run=run, item=item, now_ms=now_ms)

        await self._recompute_run_aggregates(run_id)
        return {"status": "PROMOTED" if run.apply_mode == "commit" else "COMPLETED", "diff": diff}

    async def mark_item_running(self, run_id: str, item_id: str) -> bool:
        """Mark item and run as RUNNING unless the run was already cancelled."""
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            run = await session.get(ReprocessRunRow, run_id)
            item = await session.get(ReprocessRunItemRow, item_id)
            if run is None or item is None or run.status == "CANCELLED":
                return False
            if run.status == "QUEUED":
                run.status = "RUNNING"
                run.started_at_ms = now_ms
            item.status = "RUNNING"
            return True

    async def mark_item_failed(self, run_id: str, item_id: str, error: str) -> None:
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            item = await session.get(ReprocessRunItemRow, item_id)
            if item is not None:
                item.status = "FAILED"
                item.error_message = error[:500]
                item.completed_at_ms = now_ms
        await self._recompute_run_aggregates(run_id)

    async def mark_item_cancelled(self, run_id: str, item_id: str) -> None:
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            item = await session.get(ReprocessRunItemRow, item_id)
            if item is not None:
                item.status = "CANCELLED"
                item.completed_at_ms = now_ms
        await self._recompute_run_aggregates(run_id)

    async def promote_run(self, run_id: str) -> dict[str, Any]:
        """Atomically promote a completed Dry-Run into live tables (silent, zero notifications)."""
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            run = await session.get(ReprocessRunRow, run_id)
            if run is None:
                raise KeyError(f"Reprocess run '{run_id}' not found")
            if run.status == "PROMOTED":
                return await self._serialize_run(session, run, include_items=True)
            if run.status != "COMPLETED":
                raise ValueError(
                    f"Only COMPLETED dry-run runs can be promoted (current status: {run.status})"
                )

            items = list(
                (
                    await session.execute(
                        select(ReprocessRunItemRow)
                        .where(ReprocessRunItemRow.run_id == run_id)
                        .order_by(ReprocessRunItemRow.local_date.asc())
                    )
                ).scalars()
            )
            for item in items:
                if item.status == "COMPLETED" and item.staged_payload_json:
                    await self._commit_item_in_session(session, run=run, item=item, now_ms=now_ms)

            run.status = "PROMOTED"
            run.promoted_at_ms = now_ms
            await session.flush()
            return await self._serialize_run(session, run, include_items=True)

    async def cancel_run(self, run_id: str) -> dict[str, Any]:
        """Cooperatively cancel a QUEUED or RUNNING reprocess run and pending backfill jobs."""
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            run = await session.get(ReprocessRunRow, run_id)
            if run is None:
                raise KeyError(f"Reprocess run '{run_id}' not found")
            if run.status in ("COMPLETED", "PROMOTED", "CANCELLED"):
                return await self._serialize_run(session, run, include_items=True)

            run.status = "CANCELLED"
            run.completed_at_ms = now_ms
            items = list(
                (
                    await session.execute(
                        select(ReprocessRunItemRow).where(ReprocessRunItemRow.run_id == run_id)
                    )
                ).scalars()
            )
            for item in items:
                if item.status in ("PENDING", "RUNNING"):
                    item.status = "CANCELLED"
                    item.completed_at_ms = now_ms

            pending_jobs = list(
                (
                    await session.execute(
                        select(VisionJobRow).where(
                            VisionJobRow.job_type == "reprocess_home_day",
                            VisionJobRow.status == "PENDING",
                        )
                    )
                ).scalars()
            )
            for job in pending_jobs:
                try:
                    payload = json.loads(job.payload_json)
                except ValueError:
                    continue
                if payload.get("run_id") == run_id:
                    job.status = "DONE"
                    job.last_error = "Cancelled by platform owner"
                    job.completed_at_ms = now_ms

            await session.flush()
            return await self._serialize_run(session, run, include_items=True)

    async def list_runs(self, *, limit: int = 25) -> list[dict[str, Any]]:
        async with self._db.session() as session:
            runs = list(
                (
                    await session.execute(
                        select(ReprocessRunRow)
                        .order_by(ReprocessRunRow.created_at_ms.desc())
                        .limit(limit)
                    )
                ).scalars()
            )
            return [await self._serialize_run(session, r, include_items=False) for r in runs]

    async def get_run_detail(self, run_id: str) -> dict[str, Any] | None:
        async with self._db.session() as session:
            run = await session.get(ReprocessRunRow, run_id)
            if run is None:
                return None
            return await self._serialize_run(session, run, include_items=True)

    async def _commit_item_in_session(
        self,
        session: AsyncSession,
        *,
        run: ReprocessRunRow,
        item: ReprocessRunItemRow,
        now_ms: int,
    ) -> None:
        """Atomically apply one staged item inside an open DB transaction (strictly silent)."""
        if not item.staged_payload_json:
            return
        staged = json.loads(item.staged_payload_json)

        # 1. Replace telemetry_events in [window_start_ms, window_end_ms] for full_vision runs
        if staged.get("replace_telemetry"):
            await session.execute(
                delete(TelemetryEventRow).where(
                    TelemetryEventRow.home_id == item.home_id,
                    TelemetryEventRow.timestamp_ms >= item.window_start_ms,
                    TelemetryEventRow.timestamp_ms <= item.window_end_ms,
                )
            )
            for raw_ev in staged.get("events", []):
                ev = TelemetryEvent.model_validate(raw_ev)
                session.add(
                    TelemetryEventRow(
                        event_id=str(uuid4()),
                        org_id=ev.org_id,
                        home_id=ev.home_id,
                        camera_id=ev.camera_id,
                        room_name=ev.room_name,
                        event_type=ev.event_type.value,
                        camera_state=ev.camera_state.value,
                        down_tier=ev.down_tier.value,
                        timestamp_ms=ev.timestamp_ms,
                        payload_json=ev.model_dump_json(),
                        pipeline_version=run.target_vision_version,
                        reprocess_run_id=run.run_id,
                        created_at_ms=now_ms,
                    )
                )

        # 2. Upsert analyzed_media_chunks with new summaries & version stamp
        for cu in staged.get("chunk_updates", []):
            ext_key = str(cu["external_chunk_key"])[:192]
            existing_chunk = (
                await session.execute(
                    select(AnalyzedMediaChunkRow).where(
                        AnalyzedMediaChunkRow.external_chunk_key == ext_key
                    )
                )
            ).scalar_one_or_none()
            if existing_chunk is None:
                session.add(
                    AnalyzedMediaChunkRow(
                        chunk_id=str(uuid4()),
                        home_id=item.home_id,
                        camera_id=str(cu["camera_id"]),
                        job_id=None,
                        external_chunk_key=ext_key,
                        source_kind=str(cu["source_kind"])[:32],
                        status=str(cu["status"])[:24],
                        chunk_started_at_ms=cu.get("chunk_started_at_ms"),
                        chunk_ended_at_ms=cu.get("chunk_ended_at_ms"),
                        frames_analyzed=int(cu.get("frames_analyzed") or 0),
                        frames_with_person=int(cu.get("frames_with_person") or 0),
                        persons_detected_max=int(cu.get("persons_detected_max") or 0),
                        avg_inference_ms=float(cu.get("avg_inference_ms") or 0.0),
                        final_camera_state=str(cu.get("final_camera_state") or "IDLE")[:24],
                        incident_triggered=bool(cu.get("incident_triggered")),
                        detection_summary=str(cu.get("detection_summary") or ""),
                        events_json=json.dumps(cu.get("events_list") or []),
                        error_message=cu.get("error_message"),
                        pipeline_version=run.target_vision_version,
                        reprocess_run_id=run.run_id,
                        reprocessed_at_ms=now_ms,
                        created_at_ms=now_ms,
                        analyzed_at_ms=now_ms,
                    )
                )
            else:
                existing_chunk.source_kind = str(cu["source_kind"])[:32]
                existing_chunk.status = str(cu["status"])[:24]
                existing_chunk.frames_analyzed = int(cu.get("frames_analyzed") or 0)
                existing_chunk.frames_with_person = int(cu.get("frames_with_person") or 0)
                existing_chunk.persons_detected_max = int(cu.get("persons_detected_max") or 0)
                existing_chunk.avg_inference_ms = float(cu.get("avg_inference_ms") or 0.0)
                existing_chunk.final_camera_state = str(cu.get("final_camera_state") or "IDLE")[:24]
                existing_chunk.incident_triggered = bool(cu.get("incident_triggered"))
                existing_chunk.detection_summary = str(cu.get("detection_summary") or "")
                existing_chunk.events_json = json.dumps(cu.get("events_list") or [])
                existing_chunk.error_message = cu.get("error_message")
                existing_chunk.pipeline_version = run.target_vision_version
                existing_chunk.reprocess_run_id = run.run_id
                existing_chunk.reprocessed_at_ms = now_ms
                existing_chunk.analyzed_at_ms = now_ms

        # 3. Replace derived non-MISSED caregiver visits in the window when visits were reconstructed
        if staged.get("replace_visits"):
            await session.execute(
                delete(CaregiverVisitRow).where(
                    CaregiverVisitRow.home_id == item.home_id,
                    CaregiverVisitRow.arrived_at_ms >= item.window_start_ms,
                    CaregiverVisitRow.arrived_at_ms <= item.window_end_ms,
                    CaregiverVisitRow.status != "MISSED",
                )
            )
            for v in staged.get("visits", []):
                arrived = int(v["arrived_at_ms"])
                departed = int(v["departed_at_ms"]) if v.get("departed_at_ms") is not None else None
                session.add(
                    CaregiverVisitRow(
                        visit_id=str(uuid4()),
                        home_id=item.home_id,
                        schedule_id=v.get("schedule_id"),
                        arrived_at_ms=arrived,
                        departed_at_ms=departed,
                        peak_concurrent_persons=int(v.get("peak_concurrent_persons") or 2),
                        status=str(v.get("status") or "COMPLETED"),
                        notes=v.get("notes"),
                        created_at_ms=arrived,
                        updated_at_ms=now_ms,
                    )
                )

        # 4. Annotate existing incidents with non-destructive reprocess assessment (NEVER delete/escalate!)
        if staged.get("mode") == "full_vision" and staged.get("incident_regression"):
            existing_incidents = list(
                (
                    await session.execute(
                        select(IncidentRow).where(
                            IncidentRow.home_id == item.home_id,
                            IncidentRow.created_at_ms >= item.window_start_ms,
                            IncidentRow.created_at_ms <= item.window_end_ms,
                        )
                    )
                ).scalars()
            )
            cand_events = [
                TelemetryEvent.model_validate(e)
                for e in staged.get("events", [])
                if e.get("event_type") == TelemetryEventType.INCIDENT_TRIGGERED.value
            ]
            for inc in existing_incidents:
                still_hit = any(
                    ev.camera_id == inc.camera_id
                    and abs(ev.timestamp_ms - inc.created_at_ms) <= FALSE_ALARM_MATCH_WINDOW_MS
                    for ev in cand_events
                )
                raw_details = json.loads(inc.details_json) if inc.details_json else {}
                if not isinstance(raw_details, dict):
                    raw_details = {}
                assessments = raw_details.get("reprocess_assessments")
                if not isinstance(assessments, list):
                    assessments = []
                assessments.append(
                    {
                        "run_id": run.run_id,
                        "pipeline_version": run.target_vision_version,
                        "reprocessed_at_ms": now_ms,
                        "still_triggered": still_hit,
                    }
                )
                raw_details["reprocess_assessments"] = assessments[-10:]
                inc.details_json = json.dumps(raw_details)

        # 5. Silently upsert DailyDigestRow preserving notified_at_ms & delivered_channels_json
        digest_summary_text = str(staged.get("digest_summary_text") or "")
        digest_metrics = staged.get("digest_metrics") or {}
        target_digest_ver = (
            run.target_vision_version if run.mode == "full_vision" else run.target_summary_version
        )
        existing_digest = (
            await session.execute(
                select(DailyDigestRow).where(
                    DailyDigestRow.home_id == item.home_id,
                    DailyDigestRow.local_date == item.local_date,
                )
            )
        ).scalar_one_or_none()
        if existing_digest is None:
            session.add(
                DailyDigestRow(
                    digest_id=str(uuid4()),
                    home_id=item.home_id,
                    local_date=item.local_date,
                    summary_text=digest_summary_text,
                    metrics_json=json.dumps(digest_metrics),
                    delivered_channels_json="[]",
                    pipeline_version=target_digest_ver,
                    reprocess_run_id=run.run_id,
                    sent_at_ms=now_ms,
                    notified_at_ms=None,
                )
            )
        else:
            existing_digest.summary_text = digest_summary_text
            existing_digest.metrics_json = json.dumps(digest_metrics)
            existing_digest.pipeline_version = target_digest_ver
            existing_digest.reprocess_run_id = run.run_id
            existing_digest.sent_at_ms = now_ms
            # CRITICAL: NEVER touch existing_digest.notified_at_ms or delivered_channels_json

        item.status = "PROMOTED"
        item.promoted_at_ms = now_ms
        await session.flush()

    async def _recompute_run_aggregates(self, run_id: str) -> None:
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            run = await session.get(ReprocessRunRow, run_id)
            if run is None:
                return
            items = list(
                (
                    await session.execute(
                        select(ReprocessRunItemRow).where(ReprocessRunItemRow.run_id == run_id)
                    )
                ).scalars()
            )
            done_statuses = {"COMPLETED", "PROMOTED", "SKIPPED"}
            run.items_total = len(items)
            run.items_done = sum(1 for i in items if i.status in done_statuses)
            run.items_failed = sum(1 for i in items if i.status == "FAILED")
            run.clips_found = sum(i.clips_found for i in items)
            run.clips_processed = sum(i.clips_processed for i in items)
            run.clips_skipped_no_media = sum(i.clips_skipped_no_media for i in items)
            run.frames_analyzed = sum(i.frames_analyzed for i in items)
            run.inference_cpu_ms = sum(i.inference_cpu_ms for i in items)
            run.egress_mb = round(sum(i.egress_mb for i in items), 4)
            run.vlm_calls = sum(i.vlm_calls for i in items)

            agg_diff = {
                "activity_event_delta": 0,
                "overnight_trips_delta": 0,
                "visit_delta": 0,
                "near_miss_delta": 0,
                "sit_to_stand_delta": 0,
                "digests_changed": 0,
                "prior_false_alarms": 0,
                "suppressed_false_alarms": 0,
                "new_unmatched_candidate_incidents": 0,
            }
            for it in items:
                if not it.diff_json or it.diff_json == "{}":
                    continue
                d = json.loads(it.diff_json)
                agg_diff["activity_event_delta"] += int(d.get("activity_event_delta") or 0)
                agg_diff["overnight_trips_delta"] += int(d.get("overnight_trips_delta") or 0)
                agg_diff["visit_delta"] += int(d.get("visit_delta") or 0)
                agg_diff["near_miss_delta"] += int(d.get("near_miss_delta") or 0)
                agg_diff["sit_to_stand_delta"] += int(d.get("sit_to_stand_delta") or 0)
                agg_diff["digests_changed"] += 1 if d.get("digest_changed") else 0
                agg_diff["prior_false_alarms"] += int(d.get("prior_false_alarms") or 0)
                agg_diff["suppressed_false_alarms"] += int(d.get("suppressed_false_alarms") or 0)
                agg_diff["new_unmatched_candidate_incidents"] += int(
                    d.get("new_unmatched_candidate_incidents") or 0
                )
            run.summary_diff_json = json.dumps(agg_diff)

            if run.status == "CANCELLED":
                return

            in_flight = any(i.status in ("PENDING", "RUNNING") for i in items)
            if in_flight:
                run.status = "RUNNING"
                return

            run.completed_at_ms = run.completed_at_ms or now_ms
            if run.items_failed > 0 and run.items_done == 0:
                run.status = "FAILED"
            elif all(i.status == "PROMOTED" for i in items) and items:
                run.status = "PROMOTED"
                run.promoted_at_ms = run.promoted_at_ms or now_ms
            else:
                run.status = "COMPLETED"

    async def _load_home_day_state(
        self,
        session: AsyncSession,
        *,
        home: HomeRow,
        local_date: str,
        window_start_ms: int,
        window_end_ms: int,
    ) -> tuple[
        dict[str, Any],
        list[TelemetryEventRow],
        list[CaregiverVisitRow],
        list[IncidentRow],
        list[ActivityAlertRow],
        list[CameraRow],
        list[CaregiverScheduleRow],
    ]:
        tz = ZoneInfo(home.timezone)
        tel_rows = list(
            (
                await session.execute(
                    select(TelemetryEventRow)
                    .where(
                        TelemetryEventRow.home_id == home.home_id,
                        TelemetryEventRow.timestamp_ms >= window_start_ms,
                        TelemetryEventRow.timestamp_ms <= window_end_ms,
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
                        CaregiverVisitRow.home_id == home.home_id,
                        CaregiverVisitRow.arrived_at_ms >= window_start_ms,
                        CaregiverVisitRow.arrived_at_ms <= window_end_ms,
                    )
                    .order_by(CaregiverVisitRow.arrived_at_ms.asc())
                )
            ).scalars()
        )
        incidents = list(
            (
                await session.execute(
                    select(IncidentRow).where(
                        IncidentRow.home_id == home.home_id,
                        IncidentRow.created_at_ms >= window_start_ms,
                        IncidentRow.created_at_ms <= window_end_ms,
                    )
                )
            ).scalars()
        )
        alerts = list(
            (
                await session.execute(
                    select(ActivityAlertRow).where(
                        ActivityAlertRow.home_id == home.home_id,
                        ActivityAlertRow.sent_at_ms >= window_start_ms,
                        ActivityAlertRow.sent_at_ms <= window_end_ms,
                    )
                )
            ).scalars()
        )
        cameras = list(
            (
                await session.execute(select(CameraRow).where(CameraRow.home_id == home.home_id))
            ).scalars()
        )
        schedules = list(
            (
                await session.execute(
                    select(CaregiverScheduleRow).where(CaregiverScheduleRow.home_id == home.home_id)
                )
            ).scalars()
        )
        existing_digest = (
            await session.execute(
                select(DailyDigestRow).where(
                    DailyDigestRow.home_id == home.home_id,
                    DailyDigestRow.local_date == local_date,
                )
            )
        ).scalar_one_or_none()

        tel_samples = self._telemetry_rows_to_samples(tel_rows)
        visit_samples = [
            DigestVisitSample(
                arrived_at_ms=v.arrived_at_ms,
                departed_at_ms=v.departed_at_ms,
                status=v.status,
                notes=v.notes,
            )
            for v in visits
        ]
        computed_summary, computed_metrics = build_daily_digest_content(
            home_display_name=home.display_name,
            local_date=local_date,
            tz=tz,
            telemetry_samples=tel_samples,
            visits=visit_samples,
            incident_count=len(incidents),
            alert_count=len(alerts),
            cameras=cameras,
        )
        digest_summary = (
            existing_digest.summary_text if existing_digest is not None else computed_summary
        )
        digest_metrics = (
            json.loads(existing_digest.metrics_json)
            if (existing_digest is not None and existing_digest.metrics_json)
            else computed_metrics
        )
        mobility = _extract_mobility_metrics(tel_samples)
        versions_present = sorted(
            {r.pipeline_version or "legacy/unversioned" for r in tel_rows}
            | (
                {existing_digest.pipeline_version or "legacy/unversioned"}
                if existing_digest is not None
                else set()
            )
        )
        before = _build_metrics_snapshot(
            telemetry_count=len(tel_rows),
            digest_summary_text=digest_summary,
            digest_metrics=digest_metrics,
            mobility=mobility,
            existing_incidents=incidents,
            candidate_incident_count=len(incidents),
            pipeline_versions=versions_present,
        )
        return before, tel_rows, visits, incidents, alerts, cameras, schedules

    @staticmethod
    def _telemetry_rows_to_samples(
        tel_rows: Sequence[TelemetryEventRow],
    ) -> list[DigestTelemetrySample]:
        samples: list[DigestTelemetrySample] = []
        for r in tel_rows:
            payload = json.loads(r.payload_json)
            details = payload.get("details")
            samples.append(
                DigestTelemetrySample(
                    timestamp_ms=r.timestamp_ms,
                    room_name=r.room_name,
                    event_type=r.event_type,
                    active_person_count=int(payload.get("active_person_count") or 0),
                    details=dict(details) if isinstance(details, dict) else {},
                )
            )
        return samples

    async def _serialize_run(
        self,
        session: AsyncSession,
        run: ReprocessRunRow,
        *,
        include_items: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "run_id": run.run_id,
            "initiated_by_email": run.initiated_by_email,
            "mode": run.mode,
            "apply_mode": run.apply_mode,
            "target_scope": run.target_scope,
            "target_home_ids": json.loads(run.target_home_ids_json or "[]"),
            "date_start": run.date_start,
            "date_end": run.date_end,
            "respect_vlm_opt_in": run.respect_vlm_opt_in,
            "target_vision_version": run.target_vision_version,
            "target_summary_version": run.target_summary_version,
            "status": run.status,
            "items_total": run.items_total,
            "items_done": run.items_done,
            "items_failed": run.items_failed,
            "clips_found": run.clips_found,
            "clips_processed": run.clips_processed,
            "clips_skipped_no_media": run.clips_skipped_no_media,
            "frames_analyzed": run.frames_analyzed,
            "inference_cpu_ms": run.inference_cpu_ms,
            "egress_mb": round(run.egress_mb, 4),
            "vlm_calls": run.vlm_calls,
            "summary_diff": json.loads(run.summary_diff_json or "{}"),
            "error_message": run.error_message,
            "created_at_ms": run.created_at_ms,
            "started_at_ms": run.started_at_ms,
            "completed_at_ms": run.completed_at_ms,
            "promoted_at_ms": run.promoted_at_ms,
        }
        if include_items:
            home_names = {
                h.home_id: h.display_name
                for h in (await session.execute(select(HomeRow))).scalars()
            }
            items = list(
                (
                    await session.execute(
                        select(ReprocessRunItemRow)
                        .where(ReprocessRunItemRow.run_id == run.run_id)
                        .order_by(
                            ReprocessRunItemRow.local_date.desc(),
                            ReprocessRunItemRow.home_id.asc(),
                        )
                    )
                ).scalars()
            )
            payload["items"] = [
                {
                    "item_id": it.item_id,
                    "home_id": it.home_id,
                    "home_display_name": home_names.get(it.home_id, it.home_id),
                    "local_date": it.local_date,
                    "window_start_ms": it.window_start_ms,
                    "window_end_ms": it.window_end_ms,
                    "status": it.status,
                    "clips_found": it.clips_found,
                    "clips_processed": it.clips_processed,
                    "clips_skipped_no_media": it.clips_skipped_no_media,
                    "frames_analyzed": it.frames_analyzed,
                    "inference_cpu_ms": it.inference_cpu_ms,
                    "egress_mb": round(it.egress_mb, 4),
                    "vlm_calls": it.vlm_calls,
                    "vlm_opted_in": it.vlm_opted_in,
                    "before_metrics": json.loads(it.before_metrics_json or "{}"),
                    "after_metrics": json.loads(it.after_metrics_json or "{}"),
                    "diff": json.loads(it.diff_json or "{}"),
                    "can_promote": it.status == "COMPLETED" and bool(it.staged_payload_json),
                    "error_message": it.error_message,
                    "created_at_ms": it.created_at_ms,
                    "completed_at_ms": it.completed_at_ms,
                    "promoted_at_ms": it.promoted_at_ms,
                }
                for it in items
            ]
        return payload
