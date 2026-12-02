"""Phase 5 tests: Alert Preferences, Night Awareness rules, Today/Night Timeline, Ask HearthGuard & Trends."""

from __future__ import annotations

from datetime import datetime, timedelta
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


async def _seed_home(
    api: httpx.AsyncClient,
    db: DatabaseManager,
    *,
    home_id: str,
    admin_h: dict[str, str],
    now_ms: int,
) -> None:
    async with db.session() as session, session.begin():
        session.add(
            HomeRow(
                home_id=home_id,
                display_name="Sunlit Residence",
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
        session.add(
            CameraRow(
                camera_id=f"cam_hall_{home_id}",
                home_id=home_id,
                room_name="Front Hallway",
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
            "display_name": "Primary Family Contact",
            "phone_e164": "+15550002222",
            "priority_order": 1,
            "channels": ["push", "sms"],
            "quiet_hours_start_local": "22:00",
            "quiet_hours_end_local": "07:00",
        },
    )
    assert r.status_code == 201


async def test_night_entry_door_and_restlessness_and_preferences_toggle() -> None:
    clock = SimulatedClock(start_ms=_local_ms(2026, 11, 30, 1, 0))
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
        await _seed_home(api, db, home_id="h5", admin_h=admin_h, now_ms=clock.now_ms())

        # Preferences GET/PUT round-trip
        prefs = (await api.get("/v1/homes/h5/preferences", headers=admin_h)).json()
        assert prefs["daily_digest_local"] == "20:00"
        assert prefs["night_restlessness_threshold"] == 4
        assert prefs["night_door_alert_enabled"] is True

        updated = (
            await api.put(
                "/v1/homes/h5/preferences",
                headers=admin_h,
                json={
                    "daily_digest_local": "19:30",
                    "night_restlessness_threshold": 3,
                    "morning_deadline_enabled": False,
                    "incident_retention_days": 14,
                },
            )
        ).json()
        assert updated["daily_digest_local"] == "19:30"
        assert updated["night_restlessness_threshold"] == 3
        assert updated["morning_deadline_enabled"] is False
        assert updated["incident_retention_days"] == 14

        # 2 separate overnight trips (1:00 and 1:25) stay quiet (< threshold 3)
        for idx, (hr, mn) in enumerate([(1, 0), (1, 25)]):
            clock.set_ms(_local_ms(2026, 11, 30, hr, mn))
            ev = TelemetryEvent(
                event_id=f"night_act_{idx}",
                home_id="h5",
                camera_id="cam_hall_h5",
                room_name="Front Hallway",
                timestamp_ms=clock.now_ms(),
                event_type=TelemetryEventType.PERSON_STATE,
                camera_state=CameraState.ACTIVE,
                active_person_count=1,
            )
            await api.post("/v1/telemetry", headers=internal_h, json=ev.model_dump(mode="json"))

        r_quiet = await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        assert r_quiet.json()["alerts_fired"] == 0

        # 3rd trip at 2:00 AM triggers night_restlessness (threshold=3)
        clock.set_ms(_local_ms(2026, 11, 30, 2, 0))
        ev3 = TelemetryEvent(
            event_id="night_act_2",
            home_id="h5",
            camera_id="cam_hall_h5",
            room_name="Front Hallway",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.PERSON_STATE,
            camera_state=CameraState.ACTIVE,
            active_person_count=1,
        )
        await api.post("/v1/telemetry", headers=internal_h, json=ev3.model_dump(mode="json"))
        r_restless = await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        assert r_restless.json()["alerts_fired"] == 1

        # 2:13 AM front-door exit triggers immediate night_entry_door alert bypassing quiet hours
        clock.set_ms(_local_ms(2026, 11, 30, 2, 13))
        door_ev = TelemetryEvent(
            event_id="night_door_1",
            home_id="h5",
            camera_id="cam_hall_h5",
            room_name="Front Hallway",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.ZONE_TRANSITION,
            camera_state=CameraState.ACTIVE,
            active_person_count=1,
            zone_type=ZoneType.ENTRY_DOOR,
            details={"direction": "exited_frame_via_doorway"},
        )
        await api.post("/v1/telemetry", headers=internal_h, json=door_ev.model_dump(mode="json"))

        alerts = (await api.get("/v1/homes/h5/alerts", headers=admin_h)).json()["alerts"]
        rule_types = {a["rule_type"] for a in alerts}
        assert "night_restlessness" in rule_types
        assert "night_entry_door" in rule_types

        # Morning deadline is disabled -> should NOT fire at 10:30 AM
        clock.set_ms(_local_ms(2026, 11, 30, 10, 30))
        await api.post("/v1/internal/scheduler/tick", headers=internal_h)
        alerts_after = (await api.get("/v1/homes/h5/alerts", headers=admin_h)).json()["alerts"]
        assert not any(a["rule_type"] == "morning_deadline" for a in alerts_after)

    await db.dispose()


async def test_timeline_ask_hearthguard_and_multiweek_trends_with_doctor_summary() -> None:
    base_day = datetime(2026, 11, 20, 1, 0, tzinfo=TZ_LA)
    clock = SimulatedClock(start_ms=int(base_day.timestamp() * 1000))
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
        await _seed_home(api, db, home_id="h_trends", admin_h=admin_h, now_ms=clock.now_ms())

        # Seed 10 days of routine: earlier days start at 7:45 AM, recent days drift to 8:45 AM
        final_day = base_day + timedelta(days=9)
        for offset in range(10):
            day = base_day + timedelta(days=offset)
            if offset == 9:
                # Overnight trip at 2:15 AM on the final day before morning starts
                night_dt = final_day.replace(hour=2, minute=15)
                clock.set_ms(int(night_dt.timestamp() * 1000))
                await api.post(
                    "/v1/telemetry",
                    headers=internal_h,
                    json=TelemetryEvent(
                        event_id="final_night",
                        home_id="h_trends",
                        camera_id="cam_hall_h_trends",
                        room_name="Front Hallway",
                        timestamp_ms=clock.now_ms(),
                        event_type=TelemetryEventType.PERSON_STATE,
                        camera_state=CameraState.ACTIVE,
                        active_person_count=1,
                    ).model_dump(mode="json"),
                )
            start_hour = 7 if offset < 5 else 8
            morning_dt = day.replace(hour=start_hour, minute=45)
            clock.set_ms(int(morning_dt.timestamp() * 1000))
            ev = TelemetryEvent(
                event_id=f"day_act_{offset}",
                home_id="h_trends",
                camera_id="cam_living_h_trends",
                room_name="Living Room",
                timestamp_ms=clock.now_ms(),
                event_type=TelemetryEventType.PERSON_STATE,
                camera_state=CameraState.ACTIVE,
                active_person_count=1,
            )
            await api.post("/v1/telemetry", headers=internal_h, json=ev.model_dump(mode="json"))

        clock.set_ms(int(final_day.replace(hour=10, minute=0).timestamp() * 1000))
        await api.post(
            "/v1/telemetry",
            headers=internal_h,
            json=TelemetryEvent(
                event_id="visit_in",
                home_id="h_trends",
                camera_id="cam_living_h_trends",
                room_name="Living Room",
                timestamp_ms=clock.now_ms(),
                event_type=TelemetryEventType.HOME_OCCUPANCY_CHANGED,
                camera_state=CameraState.ACTIVE,
                active_person_count=2,
                details={"from": "HOME_OCCUPIED", "to": "VISIT_ACTIVE"},
            ).model_dump(mode="json"),
        )
        clock.set_ms(int(final_day.replace(hour=11, minute=15).timestamp() * 1000))
        await api.post(
            "/v1/telemetry",
            headers=internal_h,
            json=TelemetryEvent(
                event_id="visit_out",
                home_id="h_trends",
                camera_id="cam_living_h_trends",
                room_name="Living Room",
                timestamp_ms=clock.now_ms(),
                event_type=TelemetryEventType.HOME_OCCUPANCY_CHANGED,
                camera_state=CameraState.ACTIVE,
                active_person_count=1,
                details={"from": "VISIT_ACTIVE", "to": "HOME_OCCUPIED"},
            ).model_dump(mode="json"),
        )

        clock.set_ms(int(final_day.replace(hour=14, minute=30).timestamp() * 1000))
        await api.post(
            "/v1/telemetry",
            headers=internal_h,
            json=TelemetryEvent(
                event_id="nm_final",
                home_id="h_trends",
                camera_id="cam_living_h_trends",
                room_name="Living Room",
                timestamp_ms=clock.now_ms(),
                event_type=TelemetryEventType.NEAR_MISS,
                camera_state=CameraState.ACTIVE,
                active_person_count=1,
            ).model_dump(mode="json"),
        )

        # 1. Warm narrative digest
        gen = (await api.post("/v1/homes/h_trends/digests/generate", headers=admin_h)).json()
        assert gen["narrative_text"]
        assert "Sunlit Residence" in gen["narrative_text"]
        assert "caregiver visit" in gen["narrative_text"].lower()

        # 2. Timeline + Overnight Story
        tl = (await api.get("/v1/homes/h_trends/timeline", headers=admin_h)).json()
        assert tl["overnight"]["trip_count"] == 1
        assert tl["overnight"]["status"] == "quiet"
        assert any(m["category"] == "caregiver" for m in tl["moments"])
        assert any(m["category"] == "safety" for m in tl["moments"])

        # 3. Ask HearthGuard Q&A
        ask_night = (
            await api.post(
                "/v1/homes/h_trends/ask",
                headers=admin_h,
                json={"question": "Was there any activity last night?"},
            )
        ).json()
        assert "2:15 AM" in ask_night["answer"]
        assert ask_night["grounding"] == "structured_telemetry"

        ask_visit = (
            await api.post(
                "/v1/homes/h_trends/ask",
                headers=admin_h,
                json={"question": "Was the caregiver here today?"},
            )
        ).json()
        assert "10:00 AM" in ask_visit["answer"]
        assert "75 min" in ask_visit["answer"]

        # Honest uncertainty for uncovered Kitchen / meal question
        ask_meal = (
            await api.post(
                "/v1/homes/h_trends/ask",
                headers=admin_h,
                json={"question": "Did they eat lunch?"},
            )
        ).json()
        assert "can't tell" in ask_meal["answer"].lower()
        assert ask_meal["confidence"] == "limited"

        # 4. Trends + 8-Week Doctor's-Visit Summary
        trends = (await api.get("/v1/homes/h_trends/trends?days=14", headers=admin_h)).json()
        assert len(trends["daily_points"]) == 14
        assert trends["doctor_summary"]["metrics"]["near_miss_count"] == 1
        assert trends["doctor_summary"]["metrics"]["caregiver_visit_count"] == 1
        assert trends["doctor_summary"]["metrics"]["morning_drift_minutes"] >= 25
        assert any(
            o["id"] == "morning_drift" and o["severity"] == "noteworthy"
            for o in trends["observations"]
        )
        assert "not a medical device" in trends["doctor_summary"]["disclaimer"].lower()

    await db.dispose()
