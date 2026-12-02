"""Cluster-idempotent incident lifecycle, escalation ladder, false-alarm loop, and media TTL pruning."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import structlog
from sqlalchemy import delete, select

from hearthguard_backend.ack_tokens import AckTokenSigner
from hearthguard_backend.notifiers import ContactTarget, NotificationDispatcher
from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.db.models import (
    ContactRow,
    EscalationAttemptRow,
    FalseAlarmSampleRow,
    HomeRow,
    IncidentRow,
    MediaAuditLogRow,
)
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import TelemetryEvent, TelemetryEventType

logger = structlog.get_logger(__name__)

AckAction = Literal["i_have_got_it", "false_alarm", "called_911"]
MAX_INCIDENT_FRAMES = 16


@dataclass(frozen=True)
class IncidentView:
    incident_id: str
    home_id: str
    camera_id: str
    room_name: str
    down_tier: str
    status: str
    resident_display_name: str
    resident_phone_e164: str | None
    stood_back_up_at_ms: int | None
    ack_action: str | None
    acked_by: str | None
    acked_channel: str | None
    acked_at_ms: int | None
    blurred_frames_b64: list[str]
    created_at_ms: int
    frame_metadata: list[dict[str, Any]] = field(default_factory=list)
    detection_summary: str = ""
    disclaimer: str = "HearthGuard is a general-wellness monitor and never calls 911 automatically."


class IncidentEscalationService:
    """Manages fall incident idempotency, T+0/T+2m/T+4m looping escalation, and false-alarm labeling."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        dispatcher: NotificationDispatcher,
        ack_signer: AckTokenSigner,
        public_web_base_url: str = "http://localhost:3000",
        public_api_base_url: str = "http://localhost:8080",
        clock: Clock | None = None,
        step_interval_sec: float = 120.0,  # Default: T+0 SMS/Push -> T+2m Voice -> T+4m Contact 2
        cluster_dedupe_window_sec: float = 300.0,
    ) -> None:
        self._db = db
        self._dispatcher = dispatcher
        self._signer = ack_signer
        self._web_base = public_web_base_url.rstrip("/")
        self._api_base = public_api_base_url.rstrip("/")
        self._clock: Clock = clock or SystemClock()
        self._step_ms = round(step_interval_sec * 1000)
        self._cluster_window_ms = round(cluster_dedupe_window_sec * 1000)

    async def handle_telemetry_event(self, event: TelemetryEvent) -> IncidentRow | None:
        """Process INCIDENT_TRIGGERED (idempotently) and STOOD_BACK_UP updates."""
        if event.event_type == TelemetryEventType.INCIDENT_TRIGGERED:
            return await self._open_or_attach_incident(event)
        if event.event_type == TelemetryEventType.STOOD_BACK_UP:
            return await self._record_stood_back_up(event)
        return None

    @staticmethod
    def _extract_event_frames_and_meta(
        event: TelemetryEvent,
    ) -> tuple[list[str], list[dict[str, Any]]]:
        raw_meta = event.details.get("frame_metadata")
        meta_list: list[dict[str, Any]] = (
            [dict(m) for m in raw_meta if isinstance(m, dict)] if isinstance(raw_meta, list) else []
        )
        frames: list[str] = []
        aligned_meta: list[dict[str, Any]] = []
        for idx, f in enumerate(event.blurred_frames_b64):
            if not f:
                continue
            frames.append(f)
            if idx < len(meta_list):
                aligned_meta.append(meta_list[idx])
            else:
                aligned_meta.append(
                    {
                        "timestamp_ms": event.timestamp_ms,
                        "camera_state": event.camera_state.value,
                        "phase": "alert_confirmed",
                        "caption": f"Captured frame in {event.room_name}",
                    }
                )
            if len(frames) >= MAX_INCIDENT_FRAMES:
                break

        if not frames and event.blurred_frame_b64:
            frames.append(event.blurred_frame_b64)
            aligned_meta.append(
                meta_list[0]
                if meta_list
                else {
                    "timestamp_ms": event.timestamp_ms,
                    "camera_state": event.camera_state.value,
                    "phase": "alert_confirmed",
                    "caption": f"Alert confirmed in {event.room_name}",
                }
            )
        return frames, aligned_meta

    async def _open_or_attach_incident(self, event: TelemetryEvent) -> IncidentRow:
        now_ms = self._clock.now_ms()
        cluster_id = event.details.get("cluster_id")
        cluster_key = (
            f"{event.home_id}:{event.camera_id}:cluster:{cluster_id}"
            if cluster_id is not None
            else f"{event.home_id}:{event.camera_id}:bucket:{event.timestamp_ms // self._cluster_window_ms}"
        )
        incoming_frames, incoming_meta = self._extract_event_frames_and_meta(event)

        async with self._db.session() as session, session.begin():
            # Strict cluster idempotency: reuse any open incident on this camera/cluster
            existing_stmt = (
                select(IncidentRow)
                .where(
                    IncidentRow.home_id == event.home_id,
                    IncidentRow.camera_id == event.camera_id,
                    IncidentRow.status == "OPEN",
                )
                .order_by(IncidentRow.created_at_ms.desc())
                .limit(1)
            )
            existing = (await session.execute(existing_stmt)).scalar_one_or_none()
            if existing is not None:
                if incoming_frames:
                    frames: list[str] = json.loads(existing.blurred_frames_json)
                    raw_details = json.loads(existing.details_json) if existing.details_json else {}
                    if not isinstance(raw_details, dict):
                        raw_details = {}
                    existing_meta = raw_details.get("frame_metadata")
                    if not isinstance(existing_meta, list):
                        existing_meta = []
                    for fr, fm in zip(incoming_frames, incoming_meta, strict=False):
                        if len(frames) < MAX_INCIDENT_FRAMES and fr not in frames:
                            frames.append(fr)
                            existing_meta.append(fm)
                    existing.blurred_frames_json = json.dumps(frames)
                    raw_details["frame_metadata"] = existing_meta
                    existing.details_json = json.dumps(raw_details)
                existing.updated_at_ms = now_ms
                return existing

            home = await session.get(HomeRow, event.home_id)
            retention_days = home.incident_retention_days if home is not None else 30
            resident_name = home.display_name if home is not None else "Resident"

            details_payload = dict(event.details)
            details_payload["frame_metadata"] = incoming_meta

            inc_id = str(uuid4())
            incident = IncidentRow(
                incident_id=inc_id,
                org_id=event.org_id,
                home_id=event.home_id,
                camera_id=event.camera_id,
                room_name=event.room_name,
                cluster_key=cluster_key,
                down_tier=event.down_tier.value,
                status="OPEN",
                resident_display_name=resident_name,
                blurred_frames_json=json.dumps(incoming_frames),
                details_json=json.dumps(details_payload),
                escalation_step_index=0,
                next_escalation_at_ms=now_ms,
                retention_expires_at_ms=now_ms + retention_days * 86_400_000,
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
            session.add(incident)

        # Immediately fire T+0 escalation step (Push + SMS to Contact #1)
        await self.tick_escalations()
        async with self._db.session() as session:
            fresh = await session.get(IncidentRow, inc_id)
            assert fresh is not None
            return fresh

    async def _record_stood_back_up(self, event: TelemetryEvent) -> IncidentRow | None:
        """Send movement follow-up without closing OPEN incident until a human confirms safety."""
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            stmt = (
                select(IncidentRow)
                .where(
                    IncidentRow.home_id == event.home_id,
                    IncidentRow.camera_id == event.camera_id,
                    IncidentRow.status == "OPEN",
                )
                .order_by(IncidentRow.created_at_ms.desc())
                .limit(1)
            )
            inc = (await session.execute(stmt)).scalar_one_or_none()
            if inc is None:
                return None
            inc.stood_back_up_at_ms = event.timestamp_ms
            inc.updated_at_ms = now_ms
            if event.blurred_frame_b64:
                frames: list[str] = json.loads(inc.blurred_frames_json)
                if len(frames) < MAX_INCIDENT_FRAMES:
                    frames.append(event.blurred_frame_b64)
                    inc.blurred_frames_json = json.dumps(frames)
                    raw_details = json.loads(inc.details_json) if inc.details_json else {}
                    if isinstance(raw_details, dict):
                        fmeta = raw_details.get("frame_metadata")
                        if not isinstance(fmeta, list):
                            fmeta = []
                        rec_meta = event.details.get("frame_metadata")
                        if isinstance(rec_meta, dict):
                            fmeta.append(rec_meta)
                        else:
                            fmeta.append(
                                {
                                    "timestamp_ms": event.timestamp_ms,
                                    "phase": "stood_back_up",
                                    "caption": f"Movement update: stood back up in {inc.room_name}",
                                    "camera_state": event.camera_state.value,
                                }
                            )
                        raw_details["frame_metadata"] = fmeta
                        inc.details_json = json.dumps(raw_details)

            contacts = await self._load_enabled_contacts(session, inc.home_id)

        # Notify primary contact with non-closing update
        if contacts:
            first = contacts[0]
            ack_token = self._signer.sign(
                incident_id=inc.incident_id,
                contact_id=first.contact_id,
                contact_name=first.display_name,
                now_ms=now_ms,
            )
            ack_url = f"{self._web_base}/ack/{ack_token}"
            msg = (
                f"HearthGuard update: Movement detected — {inc.resident_display_name} appears to have "
                f"stood back up in {inc.room_name}. Incident stays open until you confirm: {ack_url}"
            )
            if "sms" in first.channels:
                await self._dispatcher.send_sms(first, body=msg)
        return inc

    async def tick_escalations(self) -> int:
        """Advance all OPEN incidents whose escalation timer is due. Returns steps dispatched."""
        now_ms = self._clock.now_ms()
        dispatched = 0

        async with self._db.session() as session:
            due_ids = list(
                (
                    await session.execute(
                        select(IncidentRow.incident_id).where(
                            IncidentRow.status == "OPEN",
                            IncidentRow.next_escalation_at_ms.is_not(None),
                            IncidentRow.next_escalation_at_ms <= now_ms,
                        )
                    )
                ).scalars()
            )

        for inc_id in due_ids:
            if await self._dispatch_next_step(inc_id, now_ms):
                dispatched += 1
        return dispatched

    async def _dispatch_next_step(self, incident_id: str, now_ms: int) -> bool:
        async with self._db.session() as session:
            inc = await session.get(IncidentRow, incident_id)
            if inc is None or inc.status != "OPEN":
                return False
            contacts = await self._load_enabled_contacts(session, inc.home_id)
            if not contacts:
                logger.warning("incident_no_contacts_configured", incident_id=incident_id)
                return False

            step_idx = inc.escalation_step_index
            n_contacts = len(contacts)
            contact_idx = (step_idx // 2) % n_contacts
            cycle_num = step_idx // (2 * n_contacts)
            is_voice_step = (step_idx % 2) == 1
            contact = contacts[contact_idx]

            resident_name = inc.resident_display_name
            room_name = inc.room_name
            down_tier = inc.down_tier

        ack_token = self._signer.sign(
            incident_id=incident_id,
            contact_id=contact.contact_id,
            contact_name=contact.display_name,
            now_ms=now_ms,
        )
        ack_url = f"{self._web_base}/ack/{ack_token}"
        status_cb = f"{self._api_base}/webhooks/twilio/status"
        attempts: list[EscalationAttemptRow] = []
        sms_failed_immediately = False

        if not is_voice_step:
            # Even step (T+0, T+4m, ...): Push + SMS (fall alerts bypass quiet hours!)
            sms_body = (
                f"HearthGuard ALERT: Possible fall detected for {resident_name} in {room_name} "
                f"({down_tier}). HearthGuard never calls 911 automatically. "
                f"View blurred frame & acknowledge: {ack_url}"
            )
            if "push" in contact.channels:
                push_res = await self._dispatcher.send_push(
                    contact,
                    title=f"Possible fall in {room_name}",
                    body=f"Tap to review blurred frame for {resident_name}.",
                    ack_url=ack_url,
                )
                attempts.append(
                    EscalationAttemptRow(
                        attempt_id=str(uuid4()),
                        incident_id=incident_id,
                        contact_id=contact.contact_id,
                        cycle_number=cycle_num,
                        channel="push",
                        provider_message_sid=push_res.provider_sid,
                        delivery_status=push_res.status,
                        error_message=push_res.error,
                        sent_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                )

            if "sms" in contact.channels:
                sms_res = await self._dispatcher.send_sms(
                    contact,
                    body=sms_body,
                    status_callback_url=status_cb,
                )
                attempts.append(
                    EscalationAttemptRow(
                        attempt_id=str(uuid4()),
                        incident_id=incident_id,
                        contact_id=contact.contact_id,
                        cycle_number=cycle_num,
                        channel="sms",
                        provider_message_sid=sms_res.provider_sid,
                        delivery_status=sms_res.status,
                        error_message=sms_res.error,
                        sent_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                )
                if not sms_res.ok:
                    sms_failed_immediately = True
        else:
            # Odd step (T+2m, T+6m, ...): Twilio Programmable Voice TTS + DTMF call
            if "voice" in contact.channels:
                twiml_url = (
                    f"{self._api_base}/webhooks/twilio/voice/{incident_id}"
                    f"?contact_id={contact.contact_id}"
                )
                voice_res = await self._dispatcher.place_voice_call(
                    contact,
                    twiml_url=twiml_url,
                    status_callback_url=status_cb,
                )
                attempts.append(
                    EscalationAttemptRow(
                        attempt_id=str(uuid4()),
                        incident_id=incident_id,
                        contact_id=contact.contact_id,
                        cycle_number=cycle_num,
                        channel="voice",
                        provider_message_sid=voice_res.provider_sid,
                        delivery_status=voice_res.status,
                        error_message=voice_res.error,
                        sent_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                )

        async with self._db.session() as session, session.begin():
            inc_mut = await session.get(IncidentRow, incident_id)
            if inc_mut is None or inc_mut.status != "OPEN":
                return False
            for att in attempts:
                session.add(att)
            inc_mut.escalation_step_index += 1
            # Fast-track directly to voice call if SMS send failed immediately (§6)
            inc_mut.next_escalation_at_ms = (
                now_ms if sms_failed_immediately else (now_ms + self._step_ms)
            )
            inc_mut.updated_at_ms = now_ms

        if sms_failed_immediately:
            await self._dispatch_next_step(incident_id, now_ms)

        return True

    async def handle_twilio_status_callback(
        self,
        *,
        provider_sid: str,
        delivery_status: str,
        error_message: str | None = None,
    ) -> bool:
        """Process Twilio delivery receipt; fast-tracks to voice call immediately on SMS failure."""
        now_ms = self._clock.now_ms()
        norm_status = delivery_status.upper()
        fast_track_incident_id: str | None = None

        async with self._db.session() as session, session.begin():
            stmt = select(EscalationAttemptRow).where(
                EscalationAttemptRow.provider_message_sid == provider_sid
            )
            attempt = (await session.execute(stmt)).scalar_one_or_none()
            if attempt is None:
                return False
            attempt.delivery_status = norm_status
            attempt.error_message = error_message
            attempt.updated_at_ms = now_ms

            if attempt.channel == "sms" and norm_status in ("FAILED", "UNDELIVERED"):
                inc = await session.get(IncidentRow, attempt.incident_id)
                if inc is not None and inc.status == "OPEN":
                    inc.next_escalation_at_ms = now_ms
                    inc.updated_at_ms = now_ms
                    fast_track_incident_id = inc.incident_id

        if fast_track_incident_id is not None:
            logger.warning(
                "twilio_sms_failed_fast_tracking_voice",
                incident_id=fast_track_incident_id,
                provider_sid=provider_sid,
            )
            await self.tick_escalations()
        return True

    async def record_media_view(
        self,
        *,
        incident_id: str,
        actor: str,
        action: str = "view_incident",
        channel: str = "web_ack",
    ) -> IncidentView | None:
        """Read-only incident lookup that writes a privacy audit log entry (§7)."""
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            inc = await session.get(IncidentRow, incident_id)
            if inc is None:
                return None
            session.add(
                MediaAuditLogRow(
                    audit_id=str(uuid4()),
                    incident_id=inc.incident_id,
                    home_id=inc.home_id,
                    actor=actor,
                    action=action,
                    channel=channel,
                    viewed_at_ms=now_ms,
                )
            )
            parsed_details = json.loads(inc.details_json) if inc.details_json else {}
            raw_meta = (
                parsed_details.get("frame_metadata") if isinstance(parsed_details, dict) else []
            )
            frame_meta = (
                [m for m in raw_meta if isinstance(m, dict)] if isinstance(raw_meta, list) else []
            )
            det_summary = (
                str(parsed_details.get("detection_summary") or "")
                if isinstance(parsed_details, dict)
                else ""
            )
            return IncidentView(
                incident_id=inc.incident_id,
                home_id=inc.home_id,
                camera_id=inc.camera_id,
                room_name=inc.room_name,
                down_tier=inc.down_tier,
                status=inc.status,
                resident_display_name=inc.resident_display_name,
                resident_phone_e164=inc.resident_phone_e164,
                stood_back_up_at_ms=inc.stood_back_up_at_ms,
                ack_action=inc.ack_action,
                acked_by=inc.acked_by,
                acked_channel=inc.acked_channel,
                acked_at_ms=inc.acked_at_ms,
                blurred_frames_b64=json.loads(inc.blurred_frames_json),
                created_at_ms=inc.created_at_ms,
                frame_metadata=frame_meta,
                detection_summary=det_summary,
            )

    async def acknowledge_incident(
        self,
        *,
        incident_id: str,
        action: AckAction,
        actor: str,
        channel: str,
    ) -> IncidentRow | None:
        """Acknowledge incident, halt escalation immediately, and feed False Alarm into eval dataset."""
        now_ms = self._clock.now_ms()
        status_map = {
            "i_have_got_it": "ACKED",
            "false_alarm": "FALSE_ALARM",
            "called_911": "CALLED_911",
        }
        async with self._db.session() as session, session.begin():
            inc = await session.get(IncidentRow, incident_id)
            if inc is None:
                return None

            if inc.status == "OPEN":
                inc.status = status_map[action]
                inc.ack_action = action
                inc.acked_by = actor
                inc.acked_channel = channel
                inc.acked_at_ms = now_ms
                inc.next_escalation_at_ms = None
                inc.updated_at_ms = now_ms

                session.add(
                    MediaAuditLogRow(
                        audit_id=str(uuid4()),
                        incident_id=inc.incident_id,
                        home_id=inc.home_id,
                        actor=actor,
                        action=f"ack:{action}",
                        channel=channel,
                        viewed_at_ms=now_ms,
                    )
                )

                # Feed "False alarm" directly into our labeled evaluation dataset (§6 & §8)
                if action == "false_alarm":
                    frames: list[str] = json.loads(inc.blurred_frames_json)
                    session.add(
                        FalseAlarmSampleRow(
                            sample_id=str(uuid4()),
                            incident_id=inc.incident_id,
                            home_id=inc.home_id,
                            camera_id=inc.camera_id,
                            room_name=inc.room_name,
                            down_tier=inc.down_tier,
                            label="false_alarm",
                            blurred_frame_b64=frames[-1] if frames else None,
                            details_json=inc.details_json,
                            exported_to_eval=False,
                            created_at_ms=now_ms,
                        )
                    )
            return inc

    async def export_false_alarm_samples_jsonl(self, out_path: Path) -> int:
        """Export unexported face-blurred false-alarm samples to private JSONL for regression eval."""
        out_path.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        async with self._db.session() as session, session.begin():
            rows = list(
                (
                    await session.execute(
                        select(FalseAlarmSampleRow).where(
                            FalseAlarmSampleRow.exported_to_eval.is_(False)
                        )
                    )
                ).scalars()
            )
            if not rows:
                return 0
            with out_path.open("a", encoding="utf-8") as fh:
                for row in rows:
                    record = {
                        "sample_id": row.sample_id,
                        "incident_id": row.incident_id,
                        "home_id": row.home_id,
                        "camera_id": row.camera_id,
                        "room_name": row.room_name,
                        "down_tier": row.down_tier,
                        "label": row.label,
                        "blurred_frame_b64": row.blurred_frame_b64,
                        "details": json.loads(row.details_json),
                        "created_at_ms": row.created_at_ms,
                    }
                    fh.write(json.dumps(record) + "\n")
                    row.exported_to_eval = True
                    count += 1
        return count

    async def purge_expired_incident_media(self) -> int:
        """Enforce 30-day retention TTL: strip stored frames past `retention_expires_at_ms` (§7)."""
        now_ms = self._clock.now_ms()
        purged = 0
        async with self._db.session() as session, session.begin():
            rows = list(
                (
                    await session.execute(
                        select(IncidentRow).where(
                            IncidentRow.retention_expires_at_ms <= now_ms,
                            IncidentRow.blurred_frames_json != "[]",
                        )
                    )
                ).scalars()
            )
            for row in rows:
                row.blurred_frames_json = "[]"
                row.updated_at_ms = now_ms
                purged += 1
            await session.execute(
                delete(FalseAlarmSampleRow).where(
                    FalseAlarmSampleRow.created_at_ms <= now_ms - 90 * 86_400_000
                )
            )
        return purged

    @staticmethod
    async def _load_enabled_contacts(session: object, home_id: str) -> list[ContactTarget]:
        from sqlalchemy.ext.asyncio import AsyncSession

        assert isinstance(session, AsyncSession)
        stmt = (
            select(ContactRow)
            .where(ContactRow.home_id == home_id, ContactRow.enabled.is_(True))
            .order_by(ContactRow.priority_order.asc())
        )
        rows = list((await session.execute(stmt)).scalars())
        return [
            ContactTarget(
                contact_id=r.contact_id,
                display_name=r.display_name,
                phone_e164=r.phone_e164,
                email=r.email,
                push_subscription_json=r.push_subscription_json,
                channels=tuple(json.loads(r.channels_json)),
            )
            for r in rows
        ]
