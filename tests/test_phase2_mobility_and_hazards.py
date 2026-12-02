"""Phase 2 tests: CPU passive pose mobility analyzer, opt-in scene hazard gating, Trends mobility & RPM API."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import numpy as np

from hearthguard_backend.app import create_app
from hearthguard_backend.notifiers import FakeNotificationDispatcher
from hearthguard_core.clock import SimulatedClock
from hearthguard_core.config import CameraConfig, DetectionThresholds, HomeConfig
from hearthguard_core.db.models import CameraRow, HomeRow
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import (
    BoundingBox,
    CameraState,
    FrameMetadata,
    Keypoint,
    ObjectDetection,
    Point2D,
    Pose17,
    TelemetryEvent,
    TelemetryEventType,
    ZonePolygon,
    ZoneType,
)
from hearthguard_ring_client.source import VideoFrame
from hearthguard_vision.inference.base import FrameInferenceResult
from hearthguard_vision.inference.scene_vlm import (
    BudgetedSceneHazardAnalyzer,
    HazardVerdict,
)
from hearthguard_vision.pipeline import VisionPipeline

TZ_LA = ZoneInfo("America/Los_Angeles")


def _make_pose(
    *,
    cx: float,
    foot_y: float,
    height: float,
    torso_lean_dx: float = 0.0,
    left_ankle_dy: float = 0.0,
    right_ankle_dy: float = 0.0,
    wrist_reach_dx: float = 0.06,
    seated: bool = False,
) -> tuple[BoundingBox, Pose17]:
    top_y = max(0.02, foot_y - height)
    sh_y = top_y + height * (0.24 if not seated else 0.30)
    hip_y = top_y + height * (0.56 if not seated else 0.76)
    knee_y = top_y + height * (0.78 if not seated else 0.84)
    sh_cx = cx + torso_lean_dx
    kps = [
        Keypoint(x=sh_cx, y=top_y + height * 0.10, confidence=0.9),  # nose
        Keypoint(x=sh_cx - 0.01, y=top_y + height * 0.09, confidence=0.9),
        Keypoint(x=sh_cx + 0.01, y=top_y + height * 0.09, confidence=0.9),
        Keypoint(x=sh_cx - 0.02, y=top_y + height * 0.10, confidence=0.8),
        Keypoint(x=sh_cx + 0.02, y=top_y + height * 0.10, confidence=0.8),
        Keypoint(x=sh_cx - 0.04, y=sh_y, confidence=0.95),  # left shoulder
        Keypoint(x=sh_cx + 0.04, y=sh_y, confidence=0.95),  # right shoulder
        Keypoint(x=sh_cx - 0.06, y=(sh_y + hip_y) * 0.5, confidence=0.85),
        Keypoint(x=sh_cx + 0.06, y=(sh_y + hip_y) * 0.5, confidence=0.85),
        Keypoint(x=sh_cx - wrist_reach_dx, y=hip_y, confidence=0.9),  # left wrist
        Keypoint(x=sh_cx + wrist_reach_dx, y=hip_y, confidence=0.9),  # right wrist
        Keypoint(x=cx - 0.03, y=hip_y, confidence=0.95),  # left hip
        Keypoint(x=cx + 0.03, y=hip_y, confidence=0.95),  # right hip
        Keypoint(x=cx - 0.03, y=knee_y, confidence=0.9),  # left knee
        Keypoint(x=cx + 0.03, y=knee_y, confidence=0.9),  # right knee
        Keypoint(x=cx - 0.03, y=min(0.99, foot_y + left_ankle_dy), confidence=0.95),  # left ankle
        Keypoint(x=cx + 0.03, y=min(0.99, foot_y + right_ankle_dy), confidence=0.95),  # right ankle
    ]
    w = 0.14 if not seated else 0.17
    bbox = BoundingBox(
        x1=max(0.0, cx - w * 0.5),
        y1=top_y,
        x2=min(1.0, cx + w * 0.5),
        y2=min(1.0, foot_y),
    )
    return bbox, Pose17(keypoints=tuple(kps))


class _ScriptedPoseEngine:
    def __init__(self, frames: list[tuple[BoundingBox, Pose17]]) -> None:
        self._frames = frames
        self._idx = 0

    def infer(self, image_bgr: np.ndarray, timestamp_ms: int) -> FrameInferenceResult:
        del image_bgr
        bbox, pose = self._frames[min(self._idx, len(self._frames) - 1)]
        self._idx += 1
        return FrameInferenceResult(
            persons=[
                ObjectDetection(
                    class_id=0,
                    class_name="person",
                    confidence=0.92,
                    bbox=bbox,
                    pose=pose,
                )
            ],
            inference_ms=2.0,
            model_name="scripted_pose",
        )


def test_passive_mobility_analyzer_gait_sit_to_stand_and_support_leaning() -> None:
    """Verify CPU-only PassiveMobilityAnalyzer computes gait speed, chair rises, and leaning."""
    couch_zone = ZonePolygon(
        zone_id="z_couch",
        name="Living Room Sofa",
        zone_type=ZoneType.COUCH_CHAIR,
        points=[
            Point2D(x=0.10, y=0.55),
            Point2D(x=0.35, y=0.55),
            Point2D(x=0.35, y=0.85),
            Point2D(x=0.10, y=0.85),
        ],
    )
    cam_cfg = CameraConfig(
        camera_id="cam_mob",
        home_id="h_mob",
        room_name="Living Room",
        zones=[couch_zone],
        thresholds=DetectionThresholds(),
    )
    home_cfg = HomeConfig(home_id="h_mob", display_name="Mobility Test Home", cameras=[cam_cfg])

    frames: list[tuple[BoundingBox, Pose17]] = []
    # Phase A: Seated on sofa for 1.2s (6 frames @ 5fps)
    for _ in range(6):
        frames.append(_make_pose(cx=0.22, foot_y=0.76, height=0.20, seated=True))
    # Phase B: Rising from sofa over 1.2s (6 frames) -> completes sit-to-stand
    for i in range(6):
        frac = (i + 1) / 6.0
        frames.append(
            _make_pose(
                cx=0.22 + 0.04 * frac,
                foot_y=0.76,
                height=0.20 + 0.24 * frac,
                seated=(frac < 0.55),
            )
        )
    # Phase C: Standing clearly upright for 1.0s (5 frames) to lock in chair rise
    for _ in range(5):
        frames.append(_make_pose(cx=0.26, foot_y=0.76, height=0.44))
    # Phase D: Walking steadily across room for 3.0s (15 frames @ 5fps) with alternating ankles
    for i in range(15):
        x = 0.26 + (i + 1) * 0.032
        dy = 0.015 if i % 2 == 0 else -0.015
        frames.append(
            _make_pose(
                cx=min(0.90, x), foot_y=0.76, height=0.44, left_ankle_dy=dy, right_ankle_dy=-dy
            )
        )
    # Phase E: Cautious leaning/reaching for support for 2.6s (13 frames @ 5fps)
    for _ in range(13):
        frames.append(
            _make_pose(
                cx=0.75,
                foot_y=0.76,
                height=0.38,
                torso_lean_dx=0.07,
                wrist_reach_dx=0.14,
            )
        )

    pipeline = VisionPipeline(home_cfg, _ScriptedPoseEngine(frames))
    blank = np.zeros((180, 320, 3), dtype=np.uint8)
    ts_ms = 1_700_000_000_000
    emitted: list[TelemetryEvent] = []
    for idx in range(len(frames)):
        meta = FrameMetadata(
            camera_id="cam_mob",
            home_id="h_mob",
            timestamp_ms=ts_ms,
            width=320,
            height=180,
            frame_index=idx,
        )
        res = pipeline.process_frame(
            VideoFrame(metadata=meta, image_bgr=blank),
            include_blurred_snapshots=False,
        )
        emitted.extend(res.events)
        ts_ms += 200

    emitted.extend(pipeline.flush_mobility(ts_ms))
    mob_events = [e for e in emitted if e.event_type == TelemetryEventType.MOBILITY_SNAPSHOT]
    assert len(mob_events) >= 1
    det = mob_events[-1].details
    assert isinstance(det["gait_speed_m_s"], float)
    assert 0.25 <= det["gait_speed_m_s"] <= 1.8
    assert int(det["sit_to_stand_count"]) >= 1
    assert isinstance(det["sit_to_stand_avg_sec"], float)
    assert int(det["support_leaning_count"]) >= 1
    assert float(det["active_seconds"]) >= 2.0


def test_budgeted_scene_hazard_analyzer_enforces_kill_switches_and_budget() -> None:
    class _FakeHazardDelegate:
        def __init__(self) -> None:
            self.calls = 0

        def inspect_blurred_frame(
            self,
            *,
            home_id: str,
            room_name: str,
            blurred_jpeg_b64: str,
            check_kitchen_stove: bool = False,
        ) -> HazardVerdict | None:
            del home_id, room_name, blurred_jpeg_b64, check_kitchen_stove
            self.calls += 1
            return HazardVerdict(
                hazard_type="trip_hazard",
                confidence=0.88,
                location_hint="hallway rug",
                summary="Turned-up rug corner noticed in hallway walking path.",
            )

    delegate = _FakeHazardDelegate()
    # Disabled by default
    locked = BudgetedSceneHazardAnalyzer(delegate=delegate)
    assert (
        locked.inspect_blurred_frame(home_id="h1", room_name="Hallway", blurred_jpeg_b64="ZmFrZQ==")
        is None
    )
    assert delegate.calls == 0

    # Enabled with cap=2
    active = BudgetedSceneHazardAnalyzer(
        delegate=delegate,
        vlm_enabled=True,
        scene_hazards_enabled=True,
        monthly_cap_per_home=2,
    )
    v1 = active.inspect_blurred_frame(
        home_id="h1", room_name="Hallway", blurred_jpeg_b64="ZmFrZQ=="
    )
    v2 = active.inspect_blurred_frame(
        home_id="h1", room_name="Hallway", blurred_jpeg_b64="ZmFrZQ=="
    )
    v3 = active.inspect_blurred_frame(
        home_id="h1", room_name="Hallway", blurred_jpeg_b64="ZmFrZQ=="
    )
    assert v1 is not None and v1.hazard_type == "trip_hazard"
    assert v2 is not None
    assert v3 is None
    assert delegate.calls == 2


async def test_phase2_backend_mobility_trends_hazards_ask_and_rpm_api() -> None:
    base_day = datetime(2026, 11, 15, 9, 0, tzinfo=TZ_LA)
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
        async with db.session() as session, session.begin():
            session.add(
                HomeRow(
                    home_id="h_rpm",
                    display_name="Oakview Home",
                    timezone="America/Los_Angeles",
                    created_at_ms=clock.now_ms(),
                    updated_at_ms=clock.now_ms(),
                )
            )
            session.add(
                CameraRow(
                    camera_id="cam_lr",
                    home_id="h_rpm",
                    room_name="Living Room",
                    provider="ring_partner",
                    power_source="wired",
                    online_status="online",
                    created_at_ms=clock.now_ms(),
                    updated_at_ms=clock.now_ms(),
                )
            )
        await api.post(
            "/v1/homes/h_rpm/contacts",
            headers=admin_h,
            json={
                "contact_id": "c_rpm",
                "display_name": "Family Contact",
                "phone_e164": "+15550003333",
                "priority_order": 1,
                "channels": ["push", "sms"],
            },
        )

        # Seed 14 days of MOBILITY_SNAPSHOT telemetry: baseline 0.95 m/s -> recent 0.72 m/s + leaning
        for offset in range(14):
            day = base_day + timedelta(days=offset)
            clock.set_ms(int(day.timestamp() * 1000))
            speed = 0.95 if offset < 7 else 0.72
            leaning = 0 if offset < 10 else 2
            ev = TelemetryEvent(
                event_id=f"mob_{offset}",
                home_id="h_rpm",
                camera_id="cam_lr",
                room_name="Living Room",
                timestamp_ms=clock.now_ms(),
                event_type=TelemetryEventType.MOBILITY_SNAPSHOT,
                camera_state=CameraState.ACTIVE,
                active_person_count=1,
                details={
                    "gait_speed_m_s": speed,
                    "gait_samples": 12,
                    "cadence_spm": 98.0 if offset < 7 else 84.0,
                    "sit_to_stand_count": 3,
                    "sit_to_stand_avg_sec": 2.4,
                    "support_leaning_count": leaning,
                    "active_seconds": 1800.0,
                    "sedentary_seconds": 3600.0,
                    "ground_plane_calibrated": True,
                },
            )
            r = await api.post("/v1/telemetry", headers=internal_h, json=ev.model_dump(mode="json"))
            assert r.status_code == 202

        # Post a HAZARD_DETECTED (trip_hazard) event
        hazard_ev = TelemetryEvent(
            event_id="haz_1",
            home_id="h_rpm",
            camera_id="cam_lr",
            room_name="Hallway",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.HAZARD_DETECTED,
            camera_state=CameraState.ACTIVE,
            active_person_count=0,
            details={
                "hazard_type": "trip_hazard",
                "location_hint": "hallway doorway",
                "summary": "Possible obstacle noticed blocking usual hallway path.",
            },
        )
        await api.post("/v1/telemetry", headers=internal_h, json=hazard_ev.model_dump(mode="json"))

        alerts = (await api.get("/v1/homes/h_rpm/alerts", headers=admin_h)).json()["alerts"]
        assert any(a["rule_type"] == "trip_hazard" for a in alerts)

        # Trends includes mobility_summary, gait slowdown observation, and support-leaning observation
        trends = (await api.get("/v1/homes/h_rpm/trends?days=14", headers=admin_h)).json()
        mob = trends["mobility_summary"]
        assert mob["recent_gait_speed_m_s"] == 0.72
        assert mob["baseline_gait_speed_m_s"] == 0.95
        assert mob["gait_change_pct"] <= -15
        assert mob["total_sit_to_stand"] == 42
        assert mob["total_support_leaning"] == 8
        obs_ids = {o["id"] for o in trends["observations"]}
        assert "gait_pace" in obs_ids
        assert "support_leaning" in obs_ids

        # Ask HearthGuard answers mobility & trip-hazard questions directly
        ask_pace = (
            await api.post(
                "/v1/homes/h_rpm/ask",
                headers=admin_h,
                json={"question": "How has their walking pace been?"},
            )
        ).json()
        assert "m/s" in ask_pace["answer"]
        assert "chair-rise" in ask_pace["answer"]

        ask_haz = (
            await api.post(
                "/v1/homes/h_rpm/ask",
                headers=admin_h,
                json={"question": "Any trip hazards noticed this week?"},
            )
        ).json()
        assert "obstacle" in ask_haz["answer"].lower()

        # B2B RPM Mobility API
        rpm = (await api.get("/v1/rpm/homes/h_rpm/mobility?days=14", headers=admin_h)).json()
        assert rpm["privacy_mode"] == "video_only_zero_biometrics"
        assert rpm["summary"]["sit_to_stand_count"] == 42
        assert rpm["summary"]["support_leaning_events"] == 8
        assert len(rpm["daily_measurements"]) == 14

    await db.dispose()
