"""Phase 2 integration tests: cluster idempotency, T+0/T+2m/T+4m escalation, Twilio DTMF, POST-only ack, false-alarm loop, and dead-man watchdog."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path
from urllib.parse import urlencode

import httpx
from sqlalchemy import select

from hearthguard_backend.app import create_app
from hearthguard_backend.deadman import DeadManWatchdog
from hearthguard_backend.notifiers import FakeNotificationDispatcher
from hearthguard_core.clock import SimulatedClock
from hearthguard_core.db.models import FalseAlarmSampleRow, IncidentRow, MediaAuditLogRow
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import (
    CameraState,
    DownTier,
    TelemetryEvent,
    TelemetryEventType,
)


def _twilio_sig(url: str, params: dict[str, str], auth_token: str) -> str:
    concat = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    digest = hmac.new(auth_token.encode("utf-8"), concat.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


async def test_phase2_escalation_ladder_cluster_idempotency_and_post_only_ack(
    tmp_path: Path,
) -> None:
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    fake_notifier = FakeNotificationDispatcher()
    internal_key = "test_internal_key"
    admin_key = "test_admin_key"
    ack_secret = "test_ack_signing_secret"
    twilio_token = "test_twilio_auth_token"

    app = create_app(
        internal_api_key=internal_key,
        admin_api_key=admin_key,
        ack_signing_secret=ack_secret,
        twilio_auth_token=twilio_token,
        public_web_base_url="http://localhost:3000",
        public_api_base_url="http://testserver",
        db=db,
        notifier=fake_notifier,
        clock=clock,
    )

    transport = httpx.ASGITransport(app=app)
    internal_h = {"Authorization": f"Bearer {internal_key}"}
    admin_h = {"Authorization": f"Bearer {admin_key}"}

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
        # 0. Unauthenticated POST /v1/telemetry with invalid/empty body now returns 401 BEFORE 422!
        r_noauth = await api.post("/v1/telemetry", json={})
        assert r_noauth.status_code == 401

        # 1. Configure 2 ordered escalation contacts (even with quiet hours — falls bypass them!)
        c1 = await api.post(
            "/v1/homes/home_demo/contacts",
            headers=admin_h,
            json={
                "contact_id": "c_primary",
                "display_name": "Primary Family",
                "phone_e164": "+15550000001",
                "priority_order": 1,
                "channels": ["push", "sms", "voice"],
                "quiet_hours_start_local": "00:00",
                "quiet_hours_end_local": "23:59",
            },
        )
        assert c1.status_code == 201

        c2 = await api.post(
            "/v1/homes/home_demo/contacts",
            headers=admin_h,
            json={
                "contact_id": "c_backup",
                "display_name": "Backup Contact",
                "phone_e164": "+15550000002",
                "priority_order": 2,
                "channels": ["push", "sms", "voice"],
            },
        )
        assert c2.status_code == 201

        # 2. Fire INCIDENT_TRIGGERED -> T+0 Push + SMS to Contact 1
        inc_event = TelemetryEvent(
            home_id="home_demo",
            camera_id="cam_living",
            room_name="living_room",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.INCIDENT_TRIGGERED,
            camera_state=CameraState.INCIDENT,
            down_tier=DownTier.TIER1_OPEN_FLOOR,
            details={"cluster_id": 7},
            blurred_frame_b64="ZmFrZV9ibHVycmVkX2pwZWc=",
        )
        r_t0 = await api.post(
            "/v1/telemetry", headers=internal_h, json=inc_event.model_dump(mode="json")
        )
        assert r_t0.status_code == 202
        inc_id = r_t0.json()["incident_id"]
        assert inc_id is not None
        assert len(fake_notifier.sent) == 2
        assert [n.channel for n in fake_notifier.sent] == ["push", "sms"]
        assert fake_notifier.sent[0].contact_id == "c_primary"
        assert "never calls 911 automatically" in fake_notifier.sent[1].body
        ack_url = fake_notifier.sent[0].url
        assert ack_url is not None and "/ack/" in ack_url
        ack_token = ack_url.rsplit("/ack/", 1)[1]

        # 3. Cluster idempotency: duplicate INCIDENT_TRIGGERED on same camera does NOT spam SMS!
        dup_event = inc_event.model_copy(update={"event_id": "dup_ev_2"})
        r_dup = await api.post(
            "/v1/telemetry", headers=internal_h, json=dup_event.model_dump(mode="json")
        )
        assert r_dup.status_code == 202
        assert r_dup.json()["incident_id"] == inc_id
        assert len(fake_notifier.sent) == 2  # Zero extra SMS/Push!

        # 4. SMS link-preview safety: GET /ack/{token} is strictly READ-ONLY (logs audit, does NOT ack!)
        r_get = await api.get(f"/ack/{ack_token}")
        assert r_get.status_code == 200
        assert r_get.json()["status"] == "OPEN"
        assert r_get.json()["blurred_frames_b64"] == ["ZmFrZV9ibHVycmVkX2pwZWc="]
        assert "never calls 911 automatically" in r_get.json()["disclaimer"]

        # 5. Advance T+2m -> Twilio Voice call to Contact 1
        clock.advance(120.0)
        r_tick1 = await api.post("/v1/internal/escalations/tick", headers=internal_h)
        assert r_tick1.json()["dispatched"] == 1
        assert fake_notifier.sent[-1].channel == "voice"
        assert fake_notifier.sent[-1].contact_id == "c_primary"

        # 6. STOOD_BACK_UP update sends movement SMS WITHOUT closing OPEN incident!
        stood_ev = TelemetryEvent(
            home_id="home_demo",
            camera_id="cam_living",
            room_name="living_room",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.STOOD_BACK_UP,
            camera_state=CameraState.INCIDENT,
            down_tier=DownTier.TIER1_OPEN_FLOOR,
        )
        await api.post("/v1/telemetry", headers=internal_h, json=stood_ev.model_dump(mode="json"))
        assert "stood back up" in fake_notifier.sent[-1].body
        assert (await api.get(f"/ack/{ack_token}")).json()["status"] == "OPEN"

        # 7. Advance T+4m -> Escalates to Contact 2 (Push + SMS)
        clock.advance(120.0)
        r_tick2 = await api.post("/v1/internal/escalations/tick", headers=internal_h)
        assert r_tick2.json()["dispatched"] == 1
        assert fake_notifier.sent[-1].contact_id == "c_backup"
        assert fake_notifier.sent[-1].channel == "sms"

        # 8. Explicit POST /ack/{token} with `false_alarm` halts escalation & writes labeled eval sample!
        r_post = await api.post(f"/ack/{ack_token}", json={"action": "false_alarm"})
        assert r_post.status_code == 200
        assert r_post.json()["status"] == "FALSE_ALARM"
        assert r_post.json()["acked_channel"] == "web_ack"

        # Advancing clock further produces ZERO additional notifications
        sent_before = len(fake_notifier.sent)
        clock.advance(600.0)
        assert (await api.post("/v1/internal/escalations/tick", headers=internal_h)).json()[
            "dispatched"
        ] == 0
        assert len(fake_notifier.sent) == sent_before

        # Verify media audit logs & false-alarm dataset loop export
        async with db.session() as session:
            audits = (await session.execute(select(MediaAuditLogRow))).scalars().all()
            assert len(audits) >= 3  # 2 GET views + 1 POST ack
            fa_rows = (await session.execute(select(FalseAlarmSampleRow))).scalars().all()
            assert len(fa_rows) == 1
            assert fa_rows[0].blurred_frame_b64 == "ZmFrZV9ibHVycmVkX2pwZWc="

        export_file = tmp_path / "false_alarms.jsonl"
        exported = await app.state.incidents.export_false_alarm_samples_jsonl(export_file)
        assert exported == 1
        exported_record = json.loads(export_file.read_text(encoding="utf-8").strip())
        assert exported_record["label"] == "false_alarm"

        # Verify 30-day retention TTL purges stored blurred frames
        clock.advance(31 * 86_400.0)
        purged = await app.state.incidents.purge_expired_incident_media()
        assert purged == 1
        async with db.session() as session:
            row = await session.get(IncidentRow, inc_id)
            assert row is not None and row.blurred_frames_json == "[]"

    await db.dispose()


async def test_phase2_twilio_sms_failure_fast_track_dtmf_and_deadman_watchdog() -> None:
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    fake_notifier = FakeNotificationDispatcher()
    internal_key = "int_key"
    admin_key = "adm_key"
    twilio_token = "twilio_secret_token"

    ext_pings: list[dict[str, object]] = []

    def _mock_watchdog(req: httpx.Request) -> httpx.Response:
        ext_pings.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, text="ok")

    watchdog = DeadManWatchdog(
        db=db,
        external_ping_url="https://watchdog.example.com/ping/hearthguard",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_mock_watchdog)),
        clock=clock,
        stale_threshold_sec=180.0,
    )

    app = create_app(
        internal_api_key=internal_key,
        admin_api_key=admin_key,
        twilio_auth_token=twilio_token,
        public_api_base_url="http://testserver",
        db=db,
        notifier=fake_notifier,
        watchdog=watchdog,
        clock=clock,
    )

    transport = httpx.ASGITransport(app=app)
    internal_h = {"Authorization": f"Bearer {internal_key}"}
    admin_h = {"Authorization": f"Bearer {admin_key}"}

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
        await api.post(
            "/v1/homes/home_demo/contacts",
            headers=admin_h,
            json={
                "contact_id": "c1",
                "display_name": "Contact One",
                "phone_e164": "+15551112222",
                "priority_order": 1,
                "channels": ["sms", "voice"],
            },
        )
        ev = TelemetryEvent(
            home_id="home_demo",
            camera_id="cam_hall",
            room_name="hallway",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.INCIDENT_TRIGGERED,
            camera_state=CameraState.INCIDENT,
            down_tier=DownTier.FALL_EVENT,
        )
        r = await api.post("/v1/telemetry", headers=internal_h, json=ev.model_dump(mode="json"))
        inc_id = r.json()["incident_id"]
        sms_sid = fake_notifier.sent[0].provider_sid
        assert len(fake_notifier.sent) == 1 and fake_notifier.sent[0].channel == "sms"

        # 1. Forged Twilio status webhook rejected with 401
        status_url = "http://testserver/webhooks/twilio/status"
        form_fail = {"MessageSid": sms_sid, "MessageStatus": "undelivered", "ErrorCode": "30003"}
        r_bad = await api.post(
            "/webhooks/twilio/status",
            content=urlencode(form_fail),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": "forged",
            },
        )
        assert r_bad.status_code == 401

        # 2. Signed Twilio SMS `undelivered` receipt immediately fast-tracks to Voice call (no 2m wait!)
        r_st = await api.post(
            "/webhooks/twilio/status",
            content=urlencode(form_fail),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": _twilio_sig(status_url, form_fail, twilio_token),
            },
        )
        assert r_st.status_code == 200 and r_st.json()["matched"] is True
        assert len(fake_notifier.sent) == 2 and fake_notifier.sent[-1].channel == "voice"

        # 3. Signed Twilio Voice prompt returns TwiML Gather with "does not call 9 1 1 automatically"
        voice_url = f"http://testserver/webhooks/twilio/voice/{inc_id}?contact_id=c1"
        r_voice = await api.post(
            f"/webhooks/twilio/voice/{inc_id}?contact_id=c1",
            content="",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": _twilio_sig(voice_url, {}, twilio_token),
            },
        )
        assert r_voice.status_code == 200
        assert "Press 1 to acknowledge" in r_voice.text
        assert "does not call 9 1 1 automatically" in r_voice.text

        # 4. Invalid DTMF digit (`9`) does NOT close incident; DTMF `1` acknowledges & stops ladder!
        dtmf_url = f"http://testserver/webhooks/twilio/dtmf/{inc_id}?contact_id=c1"
        form_bad_digit = {"Digits": "9"}
        await api.post(
            f"/webhooks/twilio/dtmf/{inc_id}?contact_id=c1",
            content=urlencode(form_bad_digit),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": _twilio_sig(dtmf_url, form_bad_digit, twilio_token),
            },
        )
        async with db.session() as session:
            still_open = await session.get(IncidentRow, inc_id)
            assert still_open is not None and still_open.status == "OPEN"

        form_ack = {"Digits": "1"}
        r_dtmf = await api.post(
            f"/webhooks/twilio/dtmf/{inc_id}?contact_id=c1",
            content=urlencode(form_ack),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Twilio-Signature": _twilio_sig(dtmf_url, form_ack, twilio_token),
            },
        )
        assert r_dtmf.status_code == 200 and "escalation has stopped" in r_dtmf.text
        async with db.session() as session:
            acked = await session.get(IncidentRow, inc_id)
            assert (
                acked is not None
                and acked.status == "ACKED"
                and acked.acked_channel == "voice_dtmf"
            )

        # 5. External independent dead-man watchdog pings out & detects staleness after 180s
        r_beat = await api.post(
            "/v1/internal/deadman/beat",
            headers=internal_h,
            json={"service_name": "vision-worker", "details": {"active_streams": 1}},
        )
        assert r_beat.status_code == 200 and r_beat.json()["external_ping_ok"] is True
        assert len(ext_pings) == 1

        r_fresh = await api.get("/v1/internal/deadman/status", headers=admin_h)
        assert r_fresh.json()["services"][0]["stale"] is False

        clock.advance(200.0)
        r_stale = await api.get("/v1/internal/deadman/status", headers=admin_h)
        assert r_stale.json()["services"][0]["stale"] is True

    await watchdog.aclose()
    await db.dispose()
