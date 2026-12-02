"""Deterministic simulated-clock missing-activity & routine rule engine (§5.5 & Phase 3).

Evaluates:
- `morning_deadline` (default 10:00 local, suppressed when AWAY)
- `max_quiet_hours` (waking hours, suppressed when AWAY)
- `bathroom_dwell` (solo HOME_OCCUPIED only; suppressed during VISIT_ACTIVE & AWAY; bypasses quiet hours)
- `night_out_of_bed` (nighttime bed exit without return within N min; bypasses quiet hours)
- `device_offline` (> 10 min) & `webhook_silence` (> N hours) & `integration_revoked`
- `away_checkin` (inferred AWAY safety cap so home is never silently blind indefinitely)
- Caregiver schedule late/short/missed visit checks via `CaregiverVisitService`
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import select

from hearthguard_backend.notifiers import ContactTarget, NotificationDispatcher
from hearthguard_backend.visits import CaregiverVisitService
from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.config import DetectionThresholds
from hearthguard_core.db.models import (
    ActivityAlertRow,
    CameraRow,
    ContactRow,
    HomeRow,
    HomeStateRow,
    RingAccountRow,
    TelemetryEventRow,
)
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import (
    HomeOccupancyState,
    TelemetryEvent,
    TelemetryEventType,
    ZoneType,
)

logger = structlog.get_logger(__name__)


def _hhmm_to_minutes(hhmm: str) -> int:
    h, m = hhmm.strip().split(":")
    return int(h) * 60 + int(m)


def is_time_in_window(local_dt: datetime, start_hhmm: str, end_hhmm: str) -> bool:
    """Return True if local time falls in `[start_hhmm, end_hhmm)` (handles overnight wrap)."""
    cur = local_dt.hour * 60 + local_dt.minute
    start = _hhmm_to_minutes(start_hhmm)
    end = _hhmm_to_minutes(end_hhmm)
    if start <= end:
        return start <= cur < end
    return cur >= start or cur < end


class RoutineRuleEngine:
    """Evaluates missing-activity, device-health, and caregiver schedule rules on an injected Clock."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        dispatcher: NotificationDispatcher,
        visit_service: CaregiverVisitService,
        clock: Clock | None = None,
    ) -> None:
        self._db = db
        self._dispatcher = dispatcher
        self._visits = visit_service
        self._clock: Clock = clock or SystemClock()

    async def _ensure_home_state(self, session: object, home_id: str, now_ms: int) -> HomeStateRow:
        from sqlalchemy.ext.asyncio import AsyncSession

        assert isinstance(session, AsyncSession)
        st = await session.get(HomeStateRow, home_id)
        if st is None:
            st = HomeStateRow(
                home_id=home_id,
                occupancy_state=HomeOccupancyState.HOME_OCCUPIED.value,
                state_since_ms=now_ms,
                updated_at_ms=now_ms,
            )
            session.add(st)
            await session.flush()
        return st

    async def set_manual_away(
        self,
        *,
        home_id: str,
        until_ms: int | None,
    ) -> HomeStateRow:
        """Family one-tap PWA override ('Resident is with me until ...')."""
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            st = await self._ensure_home_state(session, home_id, now_ms)
            if until_ms is not None and until_ms > now_ms:
                st.occupancy_state = HomeOccupancyState.AWAY.value
                st.state_since_ms = now_ms
                st.manual_away_until_ms = until_ms
                st.bathroom_entered_ms = None
                st.bed_exited_night_ms = None
            else:
                st.occupancy_state = HomeOccupancyState.HOME_OCCUPIED.value
                st.state_since_ms = now_ms
                st.manual_away_until_ms = None
            st.updated_at_ms = now_ms
            return st

    async def record_webhook_heartbeat(
        self,
        *,
        home_id: str,
        event_type: str,
        now_ms: int | None = None,
    ) -> list[ActivityAlertRow]:
        """Update webhook freshness and immediately alert owner on integration/subscription loss."""
        ts_ms = now_ms if now_ms is not None else self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            home = await session.get(HomeRow, home_id)
            if home is None:
                return []
            st = await self._ensure_home_state(session, home_id, ts_ms)
            st.last_webhook_received_ms = ts_ms
            st.updated_at_ms = ts_ms

        if event_type in ("app_integration_removed", "subscription_deactivated"):
            alert = await self._emit_deduped_alert(
                home_id=home_id,
                rule_type="integration_revoked",
                dedupe_key=f"integration_revoked:{home_id}:{event_type}:{ts_ms // 3_600_000}",
                severity="URGENT",
                message=(
                    f"HearthGuard monitoring paused: Ring reported `{event_type}`. "
                    "Please reconnect your account to resume safety monitoring."
                ),
                details={"event_type": event_type},
                bypass_quiet_hours=True,
                now_ms=ts_ms,
            )
            return [alert] if alert is not None else []
        return []

    async def sync_telemetry(self, event: TelemetryEvent) -> list[ActivityAlertRow]:
        """Update persisted HomeStateRow & CaregiverVisitRow from incoming ADR-005 telemetry."""
        ts_ms = event.timestamp_ms
        visit_started = False
        visit_ended = False
        night_door_triggered = False
        night_door_room = event.room_name
        night_door_local_time = ""
        night_door_display_name = event.home_id
        tz_name = "America/Los_Angeles"
        short_visit_alert: list[ActivityAlertRow] = []

        async with self._db.session() as session, session.begin():
            home = await session.get(HomeRow, event.home_id)
            if home is None:
                home = HomeRow(
                    home_id=event.home_id,
                    org_id=event.org_id,
                    display_name=event.home_id,
                    created_at_ms=ts_ms,
                    updated_at_ms=ts_ms,
                )
                session.add(home)
                await session.flush()
            tz_name = home.timezone
            night_door_display_name = home.display_name
            thresholds = DetectionThresholds.model_validate(json.loads(home.thresholds_json))
            st = await self._ensure_home_state(session, event.home_id, ts_ms)
            local_dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).astimezone(ZoneInfo(tz_name))

            if event.active_person_count > 0:
                st.last_human_activity_ms = ts_ms
                st.last_known_camera_id = event.camera_id
                st.last_known_room = event.room_name
                if st.occupancy_state == HomeOccupancyState.AWAY.value and (
                    st.manual_away_until_ms is None or ts_ms >= st.manual_away_until_ms
                ):
                    st.occupancy_state = HomeOccupancyState.HOME_OCCUPIED.value
                    st.state_since_ms = ts_ms
                    st.manual_away_until_ms = None
                if (
                    st.occupancy_state == HomeOccupancyState.HOME_OCCUPIED.value
                    and st.bathroom_entered_ms is not None
                    and event.zone_type != ZoneType.BATHROOM_DOOR
                ):
                    st.bathroom_entered_ms = None

            if event.event_type == TelemetryEventType.HOME_OCCUPANCY_CHANGED:
                new_occ = str(event.details.get("to") or st.occupancy_state)
                old_occ = st.occupancy_state
                if new_occ != old_occ:
                    st.occupancy_state = new_occ
                    st.state_since_ms = ts_ms
                    if new_occ == HomeOccupancyState.VISIT_ACTIVE.value:
                        st.bathroom_entered_ms = None
                        st.bed_exited_night_ms = None
                        visit_started = True
                    elif old_occ == HomeOccupancyState.VISIT_ACTIVE.value:
                        visit_ended = True
                    elif new_occ == HomeOccupancyState.AWAY.value:
                        st.bathroom_entered_ms = None
                        st.bed_exited_night_ms = None

            elif event.event_type == TelemetryEventType.ZONE_TRANSITION:
                direction = str(event.details.get("direction") or "")
                from_z = str(event.details.get("from_zone") or "")
                to_z = str(event.details.get("to_zone") or "")

                if (
                    event.zone_type == ZoneType.BATHROOM_DOOR
                    and direction == "exited_frame_via_doorway"
                    and st.occupancy_state == HomeOccupancyState.HOME_OCCUPIED.value
                ):
                    st.bathroom_entered_ms = ts_ms
                    st.bathroom_camera_id = event.camera_id

                # Unexpected nighttime entry-door activity (e.g., 2:13 AM front door)
                if (
                    event.zone_type == ZoneType.ENTRY_DOOR
                    and thresholds.night_door_alert_enabled
                    and st.occupancy_state != HomeOccupancyState.AWAY.value
                    and is_time_in_window(
                        local_dt,
                        thresholds.night_window_start_local,
                        thresholds.night_window_end_local,
                    )
                ):
                    night_door_triggered = True
                    night_door_local_time = local_dt.strftime("%-I:%M %p")

                # Nighttime bed exit / return tracking
                if to_z == ZoneType.BED.value:
                    st.in_bed_currently = True
                    st.bed_exited_night_ms = None
                elif from_z == ZoneType.BED.value and to_z != ZoneType.BED.value:
                    st.in_bed_currently = False
                    if (
                        st.occupancy_state == HomeOccupancyState.HOME_OCCUPIED.value
                        and is_time_in_window(
                            local_dt,
                            thresholds.night_window_start_local,
                            thresholds.night_window_end_local,
                        )
                    ):
                        st.bed_exited_night_ms = ts_ms

            st.updated_at_ms = ts_ms

        if event.event_type == TelemetryEventType.HAZARD_DETECTED:
            hazard_kind = str(event.details.get("hazard_type") or "trip_hazard")
            summary = str(
                event.details.get("summary")
                or (
                    f"The stove may have been left unattended in the {event.room_name}."
                    if hazard_kind == "kitchen_stove"
                    else f"Possible obstacle noticed in usual walking path ({event.room_name})."
                )
            )
            rule_name = "kitchen_safety" if hazard_kind == "kitchen_stove" else "trip_hazard"
            al = await self._emit_deduped_alert(
                home_id=event.home_id,
                rule_type=rule_name,
                dedupe_key=f"{rule_name}:{event.home_id}:{event.camera_id}:{ts_ms // 3_600_000}",
                severity="URGENT" if hazard_kind == "kitchen_stove" else "WARNING",
                message=summary,
                details={
                    "room_name": event.room_name,
                    "hazard_type": hazard_kind,
                    "location_hint": str(event.details.get("location_hint") or ""),
                },
                bypass_quiet_hours=(hazard_kind == "kitchen_stove"),
                now_ms=ts_ms,
            )
            if al is not None:
                short_visit_alert.append(al)

        if night_door_triggered:
            al = await self._emit_deduped_alert(
                home_id=event.home_id,
                rule_type="night_entry_door",
                dedupe_key=f"night_entry_door:{event.home_id}:{ts_ms // 1_800_000}",
                severity="URGENT",
                message=(
                    f"Unexpected nighttime front-door activity at {night_door_display_name}: "
                    f"entry doorway crossed near {night_door_room} at {night_door_local_time}."
                ),
                details={
                    "room_name": night_door_room,
                    "local_time": night_door_local_time,
                },
                bypass_quiet_hours=True,
                now_ms=ts_ms,
            )
            if al is not None:
                short_visit_alert.append(al)

        if visit_started:
            await self._visits.record_visit_started(
                home_id=event.home_id,
                timezone_name=tz_name,
                arrived_at_ms=ts_ms,
                peak_concurrent_persons=max(2, event.active_person_count),
            )
        elif visit_ended:
            _visit, short_cand = await self._visits.record_visit_ended(
                home_id=event.home_id,
                departed_at_ms=ts_ms,
            )
            if short_cand is not None:
                al = await self._emit_deduped_alert(
                    home_id=event.home_id,
                    rule_type=short_cand.rule_type,
                    dedupe_key=short_cand.dedupe_key,
                    severity="WARNING",
                    message=short_cand.message,
                    details=short_cand.details,
                    bypass_quiet_hours=False,
                    now_ms=ts_ms,
                )
                if al is not None:
                    short_visit_alert.append(al)

        return short_visit_alert

    async def evaluate_home(self, home_id: str) -> list[ActivityAlertRow]:
        """Evaluate every Phase 3 rule for one home at `clock.now_ms()`."""
        now_ms = self._clock.now_ms()
        fired: list[ActivityAlertRow] = []

        async with self._db.session() as session, session.begin():
            home = await session.get(HomeRow, home_id)
            if home is None:
                return fired
            thresholds = DetectionThresholds.model_validate(json.loads(home.thresholds_json))
            tz = ZoneInfo(home.timezone)
            local_dt = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC).astimezone(tz)
            local_date = local_dt.strftime("%Y-%m-%d")

            st = await self._ensure_home_state(session, home_id, now_ms)
            if (
                st.manual_away_until_ms is not None
                and now_ms >= st.manual_away_until_ms
                and st.occupancy_state == HomeOccupancyState.AWAY.value
            ):
                st.occupancy_state = HomeOccupancyState.HOME_OCCUPIED.value
                st.state_since_ms = now_ms
                st.manual_away_until_ms = None
                st.updated_at_ms = now_ms

            occupancy = st.occupancy_state
            last_act_ms = st.last_human_activity_ms
            bath_entered_ms = st.bathroom_entered_ms
            bed_exited_ms = st.bed_exited_night_ms
            state_since_ms = st.state_since_ms
            manual_away_until = st.manual_away_until_ms
            last_webhook_ms = st.last_webhook_received_ms
            display_name = home.display_name
            tz_name = home.timezone

            cameras = list(
                (
                    await session.execute(select(CameraRow).where(CameraRow.home_id == home_id))
                ).scalars()
            )
            ring_accounts = list(
                (
                    await session.execute(
                        select(RingAccountRow).where(RingAccountRow.home_id == home_id)
                    )
                ).scalars()
            )

        # 1. Morning deadline rule (suppressed when AWAY)
        if thresholds.morning_deadline_enabled and occupancy != HomeOccupancyState.AWAY.value:
            m_start_h, m_start_m = (
                int(x) for x in thresholds.morning_window_start_local.split(":")
            )
            m_dead_h, m_dead_m = (int(x) for x in thresholds.morning_deadline_local.split(":"))
            morning_start_ms = int(
                local_dt.replace(
                    hour=m_start_h, minute=m_start_m, second=0, microsecond=0
                ).timestamp()
                * 1000
            )
            morning_deadline_ms = int(
                local_dt.replace(
                    hour=m_dead_h, minute=m_dead_m, second=0, microsecond=0
                ).timestamp()
                * 1000
            )
            if now_ms >= morning_deadline_ms and (
                last_act_ms is None or last_act_ms < morning_start_ms
            ):
                al = await self._emit_deduped_alert(
                    home_id=home_id,
                    rule_type="morning_deadline",
                    dedupe_key=f"morning_deadline:{home_id}:{local_date}",
                    severity="WARNING",
                    message=(
                        f"Morning check-in: No activity detected for {display_name} by "
                        f"{thresholds.morning_deadline_local} local time."
                    ),
                    details={
                        "local_date": local_date,
                        "deadline": thresholds.morning_deadline_local,
                    },
                    bypass_quiet_hours=False,
                    now_ms=now_ms,
                )
                if al is not None:
                    fired.append(al)

        # 2. Waking-hour max_quiet_hours rule (solo HOME_OCCUPIED only; suppressed when AWAY)
        if (
            thresholds.max_quiet_hours_enabled
            and occupancy == HomeOccupancyState.HOME_OCCUPIED.value
            and is_time_in_window(
                local_dt, thresholds.waking_start_local, thresholds.waking_end_local
            )
        ):
            ref_ms = last_act_ms if last_act_ms is not None else state_since_ms
            quiet_hours = (now_ms - ref_ms) / 3_600_000.0
            if quiet_hours >= thresholds.max_quiet_hours:
                bucket = int(now_ms // (thresholds.max_quiet_hours * 3_600_000))
                al = await self._emit_deduped_alert(
                    home_id=home_id,
                    rule_type="max_quiet_hours",
                    dedupe_key=f"max_quiet_hours:{home_id}:{local_date}:{bucket}",
                    severity="WARNING",
                    message=(
                        f"Unusual daytime quiet: No activity detected for {display_name} for "
                        f"{quiet_hours:.1f} hours during waking hours."
                    ),
                    details={"quiet_hours": round(quiet_hours, 2)},
                    bypass_quiet_hours=False,
                    now_ms=now_ms,
                )
                if al is not None:
                    fired.append(al)

        # 3. Solo bathroom_door dwell alert (HOME_OCCUPIED only; suppressed during VISIT_ACTIVE & AWAY)
        if (
            thresholds.bathroom_dwell_enabled
            and occupancy == HomeOccupancyState.HOME_OCCUPIED.value
            and bath_entered_ms is not None
        ):
            dwell_min = (now_ms - bath_entered_ms) / 60_000.0
            if dwell_min >= thresholds.bathroom_max_minutes:
                al = await self._emit_deduped_alert(
                    home_id=home_id,
                    rule_type="bathroom_dwell",
                    dedupe_key=f"bathroom_dwell:{home_id}:{bath_entered_ms}",
                    severity="URGENT",
                    message=(
                        f"Bathroom dwell alert: {display_name} entered the bathroom area "
                        f"{dwell_min:.0f} minutes ago and has not been seen since."
                    ),
                    details={"dwell_minutes": round(dwell_min, 1)},
                    bypass_quiet_hours=True,
                    now_ms=now_ms,
                )
                if al is not None:
                    fired.append(al)

        # 4. Nighttime out-of-bed duration alert (HOME_OCCUPIED only; URGENT, bypasses quiet hours)
        if (
            thresholds.night_out_of_bed_enabled
            and occupancy == HomeOccupancyState.HOME_OCCUPIED.value
            and bed_exited_ms is not None
        ):
            out_min = (now_ms - bed_exited_ms) / 60_000.0
            if out_min >= thresholds.night_out_of_bed_max_minutes:
                al = await self._emit_deduped_alert(
                    home_id=home_id,
                    rule_type="night_out_of_bed",
                    dedupe_key=f"night_out_of_bed:{home_id}:{bed_exited_ms}",
                    severity="URGENT",
                    message=(
                        f"Nighttime out-of-bed alert: {display_name} left bed {out_min:.0f} minutes ago "
                        "and has not returned."
                    ),
                    details={"out_of_bed_minutes": round(out_min, 1)},
                    bypass_quiet_hours=True,
                    now_ms=now_ms,
                )
                if al is not None:
                    fired.append(al)

        # 4b. Unusual nighttime restlessness (repeated overnight trips >= threshold)
        if (
            thresholds.night_restlessness_enabled
            and occupancy != HomeOccupancyState.AWAY.value
            and is_time_in_window(
                local_dt,
                thresholds.night_window_start_local,
                thresholds.night_window_end_local,
            )
        ):
            sh, sm = (int(p) for p in thresholds.night_window_start_local.split(":"))
            night_start_dt = local_dt.replace(hour=sh, minute=sm, second=0, microsecond=0)
            if local_dt < night_start_dt:
                night_start_dt -= timedelta(days=1)
            night_start_ms = int(night_start_dt.timestamp() * 1000)
            night_key = night_start_dt.strftime("%Y-%m-%d")

            async with self._db.session() as session:
                night_tel = list(
                    (
                        await session.execute(
                            select(TelemetryEventRow)
                            .where(
                                TelemetryEventRow.home_id == home_id,
                                TelemetryEventRow.timestamp_ms >= night_start_ms,
                                TelemetryEventRow.timestamp_ms <= now_ms,
                            )
                            .order_by(TelemetryEventRow.timestamp_ms.asc())
                        )
                    ).scalars()
                )
            trip_count = 0
            last_trip_ms: int | None = None
            for ev_row in night_tel:
                ev_payload = json.loads(ev_row.payload_json)
                if int(ev_payload.get("active_person_count") or 0) > 0:
                    if last_trip_ms is None or (ev_row.timestamp_ms - last_trip_ms) >= 600_000:
                        trip_count += 1
                    last_trip_ms = ev_row.timestamp_ms
            if trip_count >= thresholds.night_restlessness_threshold:
                al = await self._emit_deduped_alert(
                    home_id=home_id,
                    rule_type="night_restlessness",
                    dedupe_key=f"night_restlessness:{home_id}:{night_key}",
                    severity="WARNING",
                    message=(
                        f"Unusual nighttime activity at {display_name}: "
                        f"{trip_count} separate trips noticed since {thresholds.night_window_start_local}."
                    ),
                    details={
                        "trip_count": trip_count,
                        "threshold": thresholds.night_restlessness_threshold,
                        "night_key": night_key,
                    },
                    bypass_quiet_hours=True,
                    now_ms=now_ms,
                )
                if al is not None:
                    fired.append(al)

        # 5. Inferred AWAY safety cap check-in (never stay silently blind indefinitely)
        if occupancy == HomeOccupancyState.AWAY.value and manual_away_until is None:
            away_hours = (now_ms - state_since_ms) / 3_600_000.0
            if away_hours >= thresholds.away_max_inferred_hours:
                al = await self._emit_deduped_alert(
                    home_id=home_id,
                    rule_type="away_checkin",
                    dedupe_key=f"away_checkin:{home_id}:{state_since_ms}",
                    severity="INFO",
                    message=(
                        f"Confirming away status: {display_name} has had no interior activity for "
                        f"{away_hours:.1f} hours since exiting the entry door."
                    ),
                    details={"inferred_away_hours": round(away_hours, 2)},
                    bypass_quiet_hours=False,
                    now_ms=now_ms,
                )
                if al is not None:
                    fired.append(al)

        # 6. Camera offline > device_offline_alert_minutes ("camera blind")
        for cam in cameras:
            if cam.online_status == "offline":
                offline_min = (now_ms - cam.updated_at_ms) / 60_000.0
                if offline_min >= thresholds.device_offline_alert_minutes:
                    al = await self._emit_deduped_alert(
                        home_id=home_id,
                        rule_type="device_offline",
                        dedupe_key=f"device_offline:{cam.camera_id}:{cam.updated_at_ms}",
                        severity="URGENT",
                        message=(
                            f"Camera offline: '{cam.room_name}' has been offline for "
                            f"{offline_min:.0f} minutes — HearthGuard cannot monitor this room."
                        ),
                        details={
                            "camera_id": cam.camera_id,
                            "offline_minutes": round(offline_min, 1),
                        },
                        bypass_quiet_hours=True,
                        now_ms=now_ms,
                    )
                    if al is not None:
                        fired.append(al)

        # 7. Ring account re-auth / webhook silence check
        for acct in ring_accounts:
            if acct.auth_status != "ACTIVE":
                al = await self._emit_deduped_alert(
                    home_id=home_id,
                    rule_type="integration_revoked",
                    dedupe_key=f"reauth:{acct.ring_account_id}:{acct.updated_at_ms}",
                    severity="URGENT",
                    message=(
                        f"Ring account connection lost ({acct.auth_status}). "
                        "Please re-link Ring in HearthGuard to restore monitoring."
                    ),
                    details={
                        "ring_account_id": acct.ring_account_id,
                        "auth_status": acct.auth_status,
                    },
                    bypass_quiet_hours=True,
                    now_ms=now_ms,
                )
                if al is not None:
                    fired.append(al)

        if occupancy != HomeOccupancyState.AWAY.value and last_webhook_ms is not None:
            silent_hours = (now_ms - last_webhook_ms) / 3_600_000.0
            if silent_hours >= thresholds.webhook_silence_alert_hours:
                al = await self._emit_deduped_alert(
                    home_id=home_id,
                    rule_type="webhook_silence",
                    dedupe_key=f"webhook_silence:{home_id}:{local_date}",
                    severity="URGENT",
                    message=(
                        f"No camera webhooks received for {display_name} in {silent_hours:.1f} hours "
                        "— verify Ring connectivity and motion permissions."
                    ),
                    details={"silent_hours": round(silent_hours, 1)},
                    bypass_quiet_hours=False,
                    now_ms=now_ms,
                )
                if al is not None:
                    fired.append(al)

        # 8. Caregiver visit schedule compliance (late / missed)
        if thresholds.caregiver_schedule_alerts_enabled:
            sched_alerts = await self._visits.evaluate_schedules(
                home_id=home_id, timezone_name=tz_name, now_ms=now_ms
            )
            for cand in sched_alerts:
                al = await self._emit_deduped_alert(
                    home_id=home_id,
                    rule_type=cand.rule_type,
                    dedupe_key=cand.dedupe_key,
                    severity="WARNING",
                    message=cand.message,
                    details=cand.details,
                    bypass_quiet_hours=False,
                    now_ms=now_ms,
                )
                if al is not None:
                    fired.append(al)

        return fired

    async def evaluate_all_homes(self) -> list[ActivityAlertRow]:
        async with self._db.session() as session:
            home_ids = list((await session.execute(select(HomeRow.home_id))).scalars())
        all_fired: list[ActivityAlertRow] = []
        for hid in home_ids:
            all_fired.extend(await self.evaluate_home(hid))
        return all_fired

    async def _emit_deduped_alert(
        self,
        *,
        home_id: str,
        rule_type: str,
        dedupe_key: str,
        severity: str,
        message: str,
        details: dict[str, object],
        bypass_quiet_hours: bool,
        now_ms: int,
    ) -> ActivityAlertRow | None:
        async with self._db.session() as session, session.begin():
            existing = (
                await session.execute(
                    select(ActivityAlertRow).where(ActivityAlertRow.dedupe_key == dedupe_key)
                )
            ).scalar_one_or_none()
            if existing is not None:
                return None

            home = await session.get(HomeRow, home_id)
            tz_name = home.timezone if home is not None else "America/Los_Angeles"
            local_dt = datetime.fromtimestamp(now_ms / 1000.0, tz=UTC).astimezone(ZoneInfo(tz_name))

            alert = ActivityAlertRow(
                alert_id=str(uuid4()),
                home_id=home_id,
                rule_type=rule_type,
                dedupe_key=dedupe_key,
                severity=severity,
                message=message,
                details_json=json.dumps(details),
                sent_at_ms=now_ms,
            )
            session.add(alert)

            contacts = list(
                (
                    await session.execute(
                        select(ContactRow)
                        .where(ContactRow.home_id == home_id, ContactRow.enabled.is_(True))
                        .order_by(ContactRow.priority_order.asc())
                    )
                ).scalars()
            )

        for c in contacts:
            if (
                not bypass_quiet_hours
                and c.quiet_hours_start_local
                and c.quiet_hours_end_local
                and is_time_in_window(local_dt, c.quiet_hours_start_local, c.quiet_hours_end_local)
            ):
                continue
            target = ContactTarget(
                contact_id=c.contact_id,
                display_name=c.display_name,
                phone_e164=c.phone_e164,
                email=c.email,
                push_subscription_json=c.push_subscription_json,
                channels=tuple(json.loads(c.channels_json)),
            )
            if "sms" in target.channels and target.phone_e164:
                await self._dispatcher.send_sms(target, body=f"HearthGuard: {message}")
            elif "push" in target.channels:
                await self._dispatcher.send_push(
                    target,
                    title=f"HearthGuard ({rule_type})",
                    body=message,
                    ack_url="",
                )
            # Notify primary reachable contact for non-fall routine alerts
            break

        logger.info("activity_alert_fired", home_id=home_id, rule_type=rule_type, severity=severity)
        return alert
