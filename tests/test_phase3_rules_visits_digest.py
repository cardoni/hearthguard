"""Simulated-clock Phase 3 integration tests: every missing-activity rule, caregiver visits, 8 PM digest, and zone editor API."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from hearthguard_backend.app import create_app
from hearthguard_backend.notifiers import FakeNotificationDispatcher
from hearthguard_core.clock import SimulatedClock
from hearthguard_core.db.models import CameraRow, HomeRow
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import (
    CameraState,
    TelemetryEvent,
    TelemetryEventType,
    ZoneType,
)

TZ_LA = ZoneInfo("America/Los_Angeles")


def _local_ms(year: int, month: int, day: int, hour: int, minute: int) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=TZ_LA).timestamp() * 1000)


async def _seed_home_and_contact(
    api: httpx.AsyncClient,
    db: DatabaseManager,
    *,
    home_id: str,
    admin_h: dict[str, str],
    now_ms: int,
    quiet_start: str | None = "22:00",
    quiet_end: str | None = "07:00",
) -> None:
    async with db.session() as session, session.begin():
        session.add(
            HomeRow(
                home_id=home_id,
                display_name="Demo Residence",
                timezone="America/Los_Angeles",
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
        )
        session.add(
            CameraRow(
                camera_id=f"cam_living_{home_id}",
                home_id=home_id,
                room_name="Living Room",
                provider="ring_partner",
                power_source="wired",
                online_status="online",
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
        )
    r = await api.post(
        f"/v1/homes/{home_id}/contacts",
        headers=admin_h,
        json={
            "contact_id": f"c1_{home_id}",
            "display_name": "Primary Contact",
            "phone_e164": "+15550001111",
            "priority_order": 1,
            "channels": ["push", "sms"],
            "quiet_hours_start_local": quiet_start,
            "quiet_hours_end_local": quiet_end,
        },
    )
    assert r.status_code == 201


async def test_phase3_simulated_clock_inactivity_rules_and_away_visit_suppression() -> None:
    # Monday, Nov 30, 2026 02:00 AM America/Los_Angeles
    clock = SimulatedClock(start_ms=_local_ms(2026, 11, 30, 2, 0))
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    notifier = FakeNotificationDispatcher()
    internal_h = {"Authorization": "Bearer int_k"}
    admin_h = {"Authorization": "Bearer adm_k"}
    app = create_app(
        internal_api_key="int_k",
        admin_api_key="adm_k",
        db=db,
        notifier=notifier,
        clock=clock,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        await _seed_home_and_contact(api, db, home_id="h1", admin_h=admin_h, now_ms=clock.now_ms())

        # 1. Nighttime out-of-bed alert (02:00 exit bed -> 02:30 alert bypassing 22:00-07:00 quiet hours!)
        bed_exit = TelemetryEvent(
            home_id="h1",
            camera_id="cam_living_h1",
            room_name="Bedroom",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.ZONE_TRANSITION,
            camera_state=CameraState.ACTIVE,
            active_person_count=1,
            zone_type=ZoneType.FLOOR,
            details={"from_zone": "bed", "to_zone": "floor"},
        )
        await api.post("/v1/telemetry", headers=internal_h, json=bed_exit.model_dump(mode="json"))

        clock.set_ms(_local_ms(2026, 11, 30, 2, 30))
        r_night = await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        assert r_night.json()["alerts_fired"] == 1
        assert any("Nighttime out-of-bed" in n.body for n in notifier.sent)

        # Return to bed clears nighttime timer
        bed_return = bed_exit.model_copy(
            update={
                "event_id": "bed_ret_1",
                "timestamp_ms": clock.now_ms(),
                "zone_type": ZoneType.BED,
                "details": {"from_zone": "floor", "to_zone": "bed"},
            }
        )
        await api.post("/v1/telemetry", headers=internal_h, json=bed_return.model_dump(mode="json"))

        # 2. Morning deadline (10:05 AM local with zero motion since 04:00 AM -> fires morning_deadline!)
        clock.set_ms(_local_ms(2026, 11, 30, 10, 5))
        await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        alerts = (await api.get("/v1/homes/h1/alerts", headers=admin_h)).json()["alerts"]
        rule_types = {a["rule_type"] for a in alerts}
        assert "morning_deadline" in rule_types

        # Repeated tick at 10:15 does NOT duplicate morning_deadline
        clock.set_ms(_local_ms(2026, 11, 30, 10, 15))
        r_dup = await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        assert r_dup.json()["alerts_fired"] == 0

        # 3. Solo bathroom_door dwell alert (enters at 11:00 -> fires at 11:45!)
        clock.set_ms(_local_ms(2026, 11, 30, 11, 0))
        bath_ev = TelemetryEvent(
            home_id="h1",
            camera_id="cam_living_h1",
            room_name="Hallway",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.ZONE_TRANSITION,
            camera_state=CameraState.ACTIVE,
            active_person_count=0,
            zone_type=ZoneType.BATHROOM_DOOR,
            details={"direction": "exited_frame_via_doorway"},
        )
        await api.post("/v1/telemetry", headers=internal_h, json=bath_ev.model_dump(mode="json"))
        clock.set_ms(_local_ms(2026, 11, 30, 11, 45))
        await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        alerts = (await api.get("/v1/homes/h1/alerts", headers=admin_h)).json()["alerts"]
        assert any(a["rule_type"] == "bathroom_dwell" for a in alerts)

        # Resident reappears -> clears bathroom dwell; then 5.5h daytime silence -> fires max_quiet_hours
        reappear = TelemetryEvent(
            home_id="h1",
            camera_id="cam_living_h1",
            room_name="Living Room",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.PERSON_STATE,
            camera_state=CameraState.ACTIVE,
            active_person_count=1,
        )
        await api.post("/v1/telemetry", headers=internal_h, json=reappear.model_dump(mode="json"))
        clock.set_ms(_local_ms(2026, 11, 30, 17, 20))
        await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        alerts = (await api.get("/v1/homes/h1/alerts", headers=admin_h)).json()["alerts"]
        assert any(a["rule_type"] == "max_quiet_hours" for a in alerts)

        # 4. Device offline > 10 minutes fires device_offline alert
        async with db.session() as session, session.begin():
            cam = await session.get(CameraRow, "cam_living_h1")
            assert cam is not None
            cam.online_status = "offline"
            cam.updated_at_ms = clock.now_ms()
        clock.advance(12 * 60.0)
        await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        alerts = (await api.get("/v1/homes/h1/alerts", headers=admin_h)).json()["alerts"]
        assert any(a["rule_type"] == "device_offline" for a in alerts)

        # 5. AWAY suppresses morning_deadline and max_quiet_hours (tested on separate home h_away)
        await _seed_home_and_contact(
            api, db, home_id="h_away", admin_h=admin_h, now_ms=clock.now_ms()
        )
        # Set AWAY for 18 hours (covers next morning 10:00 AM + daytime)
        r_away = await api.post(
            "/v1/homes/h_away/away",
            headers=admin_h,
            json={"until_ms": _local_ms(2026, 12, 1, 16, 0)},
        )
        assert r_away.status_code == 200 and r_away.json()["occupancy_state"] == "AWAY"

        clock.set_ms(_local_ms(2026, 12, 1, 13, 30))
        await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        away_alerts = (await api.get("/v1/homes/h_away/alerts", headers=admin_h)).json()["alerts"]
        assert not any(
            a["rule_type"] in ("morning_deadline", "max_quiet_hours") for a in away_alerts
        )

    await db.dispose()


async def test_phase3_caregiver_visit_schedules_nightly_digest_and_zone_persistence() -> None:
    # Monday, Nov 30, 2026 08:30 AM America/Los_Angeles
    clock = SimulatedClock(start_ms=_local_ms(2026, 11, 30, 8, 30))
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    notifier = FakeNotificationDispatcher()
    internal_h = {"Authorization": "Bearer int_k"}
    admin_h = {"Authorization": "Bearer adm_k"}
    app = create_app(
        internal_api_key="int_k",
        admin_api_key="adm_k",
        db=db,
        notifier=notifier,
        clock=clock,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        await _seed_home_and_contact(api, db, home_id="h2", admin_h=admin_h, now_ms=clock.now_ms())

        # 1. Save interactive zones via PUT API & verify persistence
        r_zones = await api.put(
            "/v1/homes/h2/cameras/cam_living_h2/zones",
            headers=admin_h,
            json={
                "zones": [
                    {
                        "zone_id": "z_bed_1",
                        "name": "Main Bed",
                        "zone_type": "bed",
                        "points": [
                            {"x": 0.1, "y": 0.4},
                            {"x": 0.5, "y": 0.4},
                            {"x": 0.5, "y": 0.7},
                            {"x": 0.1, "y": 0.7},
                        ],
                    }
                ]
            },
        )
        assert r_zones.status_code == 200 and r_zones.json()["zone_count"] == 1
        cams = (await api.get("/v1/homes/h2/cameras", headers=admin_h)).json()["cameras"]
        assert len(cams[0]["zones"]) == 1 and cams[0]["zones"][0]["zone_type"] == "bed"

        # 2. Configure Mon/Wed/Fri 09:00-11:00 caregiver schedule (grace 20m, min duration 60m)
        r_sched = await api.post(
            "/v1/homes/h2/schedules",
            headers=admin_h,
            json={
                "schedule_id": "sched_mwf",
                "label": "MWF Morning Care",
                "days_of_week": [0, 2, 4],
                "start_local_hhmm": "09:00",
                "end_local_hhmm": "11:00",
                "late_grace_minutes": 20,
                "min_duration_minutes": 60,
                "alert_on_late_or_missed": True,
            },
        )
        assert r_sched.status_code == 201

        # Record morning activity at 08:30 so morning_deadline won't trigger
        act = TelemetryEvent(
            home_id="h2",
            camera_id="cam_living_h2",
            room_name="Living Room",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.PERSON_STATE,
            camera_state=CameraState.ACTIVE,
            active_person_count=1,
        )
        await api.post("/v1/telemetry", headers=internal_h, json=act.model_dump(mode="json"))

        # 09:25 AM with no arrival yet -> caregiver_late alert!
        clock.set_ms(_local_ms(2026, 11, 30, 9, 25))
        await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        alerts = (await api.get("/v1/homes/h2/alerts", headers=admin_h)).json()["alerts"]
        assert any(a["rule_type"] == "caregiver_late" for a in alerts)

        # Caregiver arrives at 09:30 (VISIT_ACTIVE) and leaves after only 30 min (SHORT visit!)
        clock.set_ms(_local_ms(2026, 11, 30, 9, 30))
        vis_start = TelemetryEvent(
            home_id="h2",
            camera_id="cam_living_h2",
            room_name="Living Room",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.HOME_OCCUPANCY_CHANGED,
            camera_state=CameraState.ACTIVE,
            active_person_count=2,
            details={"from": "HOME_OCCUPIED", "to": "VISIT_ACTIVE"},
        )
        await api.post("/v1/telemetry", headers=internal_h, json=vis_start.model_dump(mode="json"))

        clock.set_ms(_local_ms(2026, 11, 30, 10, 0))
        vis_end = TelemetryEvent(
            home_id="h2",
            camera_id="cam_living_h2",
            room_name="Living Room",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.HOME_OCCUPANCY_CHANGED,
            camera_state=CameraState.ACTIVE,
            active_person_count=1,
            details={"from": "VISIT_ACTIVE", "to": "HOME_OCCUPIED"},
        )
        await api.post("/v1/telemetry", headers=internal_h, json=vis_end.model_dump(mode="json"))

        visits = (await api.get("/v1/homes/h2/visits", headers=admin_h)).json()["visits"]
        assert len(visits) == 1
        assert visits[0]["status"] == "SHORT"
        assert visits[0]["duration_minutes"] == 30.0

        # Log a near-miss during the afternoon
        clock.set_ms(_local_ms(2026, 11, 30, 15, 0))
        nm = TelemetryEvent(
            home_id="h2",
            camera_id="cam_living_h2",
            room_name="Living Room",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.NEAR_MISS,
            camera_state=CameraState.ACTIVE,
            active_person_count=1,
        )
        await api.post("/v1/telemetry", headers=internal_h, json=nm.model_dump(mode="json"))

        # 3. Nightly digest does NOT deliver at 19:50; delivers ONCE at 20:05 local!
        clock.set_ms(_local_ms(2026, 11, 30, 19, 50))
        r_early = await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        assert r_early.json()["digests_delivered"] == 0
        early_digests = (await api.get("/v1/homes/h2/digests", headers=admin_h)).json()["digests"]
        assert len(early_digests) == 1
        assert early_digests[0]["notified_at_ms"] is None
        assert "1 near-miss(es)" in early_digests[0]["summary_text"]

        clock.set_ms(_local_ms(2026, 11, 30, 20, 5))
        r_due = await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        assert r_due.json()["digests_delivered"] == 1

        # Second tick at 20:30 does NOT send duplicate digest
        clock.set_ms(_local_ms(2026, 11, 30, 20, 30))
        r_again = await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        assert r_again.json()["digests_delivered"] == 0

        digests = (await api.get("/v1/homes/h2/digests", headers=admin_h)).json()["digests"]
        assert len(digests) == 1
        text = digests[0]["summary_text"]
        assert "HearthGuard Daily Digest" in text
        assert "1 near-miss(es)" in text
        assert "30m, short" in text
        assert "1/1 online" in text
        assert digests[0]["notified_at_ms"] is not None

    await db.dispose()


def _digest_notifications(notifier: FakeNotificationDispatcher) -> list[str]:
    return [note.body for note in notifier.sent if "HearthGuard Daily Digest" in note.body]


async def test_on_demand_summary_updates_through_the_day_and_keeps_history() -> None:
    clock = SimulatedClock(start_ms=_local_ms(2026, 11, 30, 9, 0))
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    notifier = FakeNotificationDispatcher()
    internal_h = {"Authorization": "Bearer int_k"}
    admin_h = {"Authorization": "Bearer adm_k"}
    app = create_app(
        internal_api_key="int_k",
        admin_api_key="adm_k",
        db=db,
        notifier=notifier,
        clock=clock,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        await _seed_home_and_contact(api, db, home_id="h2", admin_h=admin_h, now_ms=clock.now_ms())
        morning = TelemetryEvent(
            home_id="h2",
            camera_id="cam_living_h2",
            room_name="Kitchen",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.PERSON_STATE,
            camera_state=CameraState.ACTIVE,
            active_person_count=1,
        )
        assert (
            await api.post(
                "/v1/telemetry", headers=internal_h, json=morning.model_dump(mode="json")
            )
        ).status_code == 202

        clock.set_ms(_local_ms(2026, 11, 30, 9, 5))
        first = await api.post("/v1/homes/h2/digests/generate", headers=admin_h)
        assert first.status_code == 200
        first_body = first.json()
        assert first_body["newly_generated"] is True
        assert first_body["local_date"] == "2026-11-30"
        assert first_body["notified_at_ms"] is None
        assert "0 near-miss(es)" in first_body["summary_text"]
        assert "Kitchen" in first_body["summary_text"]
        assert _digest_notifications(notifier) == []

        clock.set_ms(_local_ms(2026, 11, 30, 15, 0))
        near_miss = TelemetryEvent(
            home_id="h2",
            camera_id="cam_living_h2",
            room_name="Living Room",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.NEAR_MISS,
            camera_state=CameraState.ACTIVE,
            active_person_count=1,
        )
        assert (
            await api.post(
                "/v1/telemetry", headers=internal_h, json=near_miss.model_dump(mode="json")
            )
        ).status_code == 202

        clock.set_ms(_local_ms(2026, 11, 30, 15, 5))
        second = await api.post("/v1/homes/h2/digests/generate", headers=admin_h)
        assert second.status_code == 200
        second_body = second.json()
        assert second_body["newly_generated"] is False
        assert second_body["digest_id"] == first_body["digest_id"]
        assert "1 near-miss(es)" in second_body["summary_text"]
        assert _digest_notifications(notifier) == []

        clock.set_ms(_local_ms(2026, 11, 30, 18, 0))
        midday = await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        assert midday.status_code == 200
        assert midday.json()["digests_delivered"] == 0
        stored = (await api.get("/v1/homes/h2/digests", headers=admin_h)).json()["digests"]
        assert len(stored) == 1
        assert stored[0]["notified_at_ms"] is None
        assert "1 near-miss(es)" in stored[0]["summary_text"]

        clock.set_ms(_local_ms(2026, 11, 30, 20, 5))
        due = await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        assert due.json()["digests_delivered"] == 1
        assert len(_digest_notifications(notifier)) == 2

        clock.set_ms(_local_ms(2026, 11, 30, 20, 40))
        again = await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        assert again.json()["digests_delivered"] == 0
        assert len(_digest_notifications(notifier)) == 2
        november_text = (await api.get("/v1/homes/h2/digests", headers=admin_h)).json()["digests"][
            0
        ]["summary_text"]
        assert "1 near-miss(es)" in november_text

        clock.set_ms(_local_ms(2026, 12, 1, 9, 0))
        next_day = await api.post("/v1/homes/h2/digests/generate", headers=admin_h)
        assert next_day.status_code == 200
        assert next_day.json()["local_date"] == "2026-12-01"
        assert next_day.json()["newly_generated"] is True
        assert "0 near-miss(es)" in next_day.json()["summary_text"]
        history = (await api.get("/v1/homes/h2/digests", headers=admin_h)).json()["digests"]
        assert [row["local_date"] for row in history] == ["2026-12-01", "2026-11-30"]
        assert history[1]["summary_text"] == november_text

    await db.dispose()
