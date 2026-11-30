"""Security tests for fail-closed HTTP auth, debug UI gating, OAuth TTL, and XSS hardening."""

from __future__ import annotations

import base64

import httpx
import numpy as np
import pytest
from eval.synthetic_scenarios import _make_pose, _person_det
from numpy.typing import NDArray

from hearthguard_backend.app import _default_auth_config, create_app
from hearthguard_backend.debug_overlay import DEBUG_LIVE_HTML
from hearthguard_core.clock import SimulatedClock
from hearthguard_core.config import CameraConfig, HomeConfig
from hearthguard_core.crypto import TokenCipher, generate_encryption_key_b64
from hearthguard_core.db.queue import DurableJobQueue
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import (
    CameraProvider,
    CameraState,
    FrameMetadata,
    PowerSource,
    TelemetryEvent,
    TelemetryEventType,
)
from hearthguard_ring_client.auth import RingAuthConfig
from hearthguard_ring_client.fake_server import FakeRingPartnerServer
from hearthguard_ring_client.ring_partner import RingPartnerClient
from hearthguard_ring_client.source import VideoFrame
from hearthguard_vision.inference.base import FrameInferenceResult
from hearthguard_vision.pipeline import VisionPipeline
from hearthguard_vision.worker import VisionQueueWorker


def _sample_telemetry() -> dict[str, object]:
    ev = TelemetryEvent(
        home_id="home_demo",
        camera_id="cam_living",
        room_name="living_room",
        timestamp_ms=1_000_000,
        event_type=TelemetryEventType.HEARTBEAT,
        camera_state=CameraState.IDLE,
    )
    return ev.model_dump(mode="json")


def _basic_header(user: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
    return {"Authorization": f"Basic {token}"}


class _DummyEngine:
    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        del frame_bgr, timestamp_ms
        bbox, pose = _make_pose(cx=0.50, foot_y=0.80, height=0.44, torso_angle_deg=2.0)
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose)],
            inference_ms=5.0,
            model_name="dummy",
        )


async def test_unconfigured_keys_fail_closed_with_503_and_debug_defaults_404() -> None:
    app = create_app(
        webhook_hmac_secret="",
        internal_api_key="",
        admin_api_key="",
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
        # Health endpoints remain public for orchestration probes
        assert (await api.get("/healthz")).status_code == 200
        assert (await api.get("/readyz")).status_code == 200

        # Unconfigured keys fail closed (503), never open
        assert (await api.post("/v1/telemetry", json=_sample_telemetry())).status_code == 503
        assert (
            await api.get("/auth/ring/start", params={"home_id": "home_demo"})
        ).status_code == 503
        assert (
            await api.post("/auth/ring/token", data={"code": "c", "client_id": "cid"})
        ).status_code == 503
        assert (
            await api.get("/auth/ring/link", params={"nonce": "abc", "time": "1771130906289"})
        ).status_code == 503
        assert (
            await api.post(
                "/auth/ring/link/complete", data={"nonce": "abc", "time": "1771130906289"}
            )
        ).status_code == 503
        assert (await api.get("/v1/homes/home_demo/cameras")).status_code == 503
        assert (await api.post("/v1/ring/accounts/acct_1/sync-devices")).status_code == 503

        # Debug endpoints disabled by default -> 404
        assert (await api.get("/debug/live")).status_code == 404
        assert (await api.get("/debug/cameras")).status_code == 404
        assert (await api.get("/debug/snapshot/cam_living")).status_code == 404
        assert (
            await api.post("/debug/frame/cam_living", content=b"\xff\xd8\xff")
        ).status_code == 404


async def test_role_isolation_bearer_and_basic_auth_and_debug_gating() -> None:
    internal_key = "internal_secret_token"
    admin_key = "admin_secret_token"
    internal_headers = {"Authorization": f"Bearer {internal_key}"}
    admin_bearer = {"Authorization": f"Bearer {admin_key}"}
    admin_basic = _basic_header("operator", admin_key)

    # 1. Even with valid keys, debug routes return 404 unless explicitly opted in
    app_no_debug = create_app(internal_api_key=internal_key, admin_api_key=admin_key)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_no_debug), base_url="http://testserver"
    ) as api:
        assert (await api.get("/debug/live", headers=admin_bearer)).status_code == 404
        assert (await api.get("/debug/cameras", headers=admin_basic)).status_code == 404
        assert (
            await api.get("/debug/snapshot/cam_living", headers=admin_bearer)
        ).status_code == 404
        assert (
            await api.post(
                "/debug/frame/cam_living", content=b"\xff\xd8\xff", headers=internal_headers
            )
        ).status_code == 404

    # 2. With debug explicitly enabled, enforce strict role separation + Basic/Bearer auth
    app = create_app(
        internal_api_key=internal_key,
        admin_api_key=admin_key,
        enable_debug_ui=True,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        # Missing/wrong auth rejected with 401
        assert (await api.post("/v1/telemetry", json=_sample_telemetry())).status_code == 401
        assert (
            await api.post("/v1/telemetry", json=_sample_telemetry(), headers=admin_bearer)
        ).status_code == 401
        assert (
            await api.post("/v1/telemetry", json=_sample_telemetry(), headers=internal_headers)
        ).status_code == 202

        # Cross-role: internal key cannot call admin routes
        assert (
            await api.get("/v1/homes/home_demo/cameras", headers=internal_headers)
        ).status_code == 401
        assert (
            await api.get(
                "/auth/ring/start", params={"home_id": "home_demo"}, headers=internal_headers
            )
        ).status_code == 401
        assert (
            await api.post("/v1/ring/accounts/acct_1/sync-devices", headers=internal_headers)
        ).status_code == 401
        assert (
            await api.get("/v1/homes/home_demo/cameras", headers=admin_bearer)
        ).status_code == 200

        # Debug frame publish requires internal key (admin key rejected)
        assert (
            await api.post("/debug/frame/cam_living", content=b"\xff\xd8\xff", headers=admin_bearer)
        ).status_code == 401
        assert (
            await api.post(
                "/debug/frame/cam_living", content=b"\xff\xd8\xff", headers=internal_headers
            )
        ).status_code == 204

        # Debug read routes reject unauthenticated / malformed Basic auth with 401 Basic challenge
        r_unauth = await api.get("/debug/live")
        assert r_unauth.status_code == 401
        assert r_unauth.headers["www-authenticate"].startswith("Basic ")

        r_bad_basic = await api.get(
            "/debug/cameras", headers={"Authorization": "Basic !!!not_valid_base64!!!"}
        )
        assert r_bad_basic.status_code == 401

        r_wrong_basic = await api.get("/debug/cameras", headers=_basic_header("operator", "wrong"))
        assert r_wrong_basic.status_code == 401

        # Valid browser HTTP Basic auth works on all debug read routes with Cache-Control: no-store
        r_live = await api.get("/debug/live", headers=admin_basic)
        assert r_live.status_code == 200
        assert r_live.headers.get("cache-control") == "no-store"

        r_cams = await api.get("/debug/cameras", headers=admin_basic)
        assert r_cams.status_code == 200
        assert r_cams.headers.get("cache-control") == "no-store"
        assert r_cams.json()["cameras"][0]["camera_id"] == "cam_living"

        r_snap = await api.get("/debug/snapshot/cam_living", headers=admin_basic)
        assert r_snap.status_code == 200
        assert r_snap.headers.get("cache-control") == "no-store"


async def test_oauth_state_ttl_expiration_and_single_use() -> None:
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    fake_ring = FakeRingPartnerServer(clock=clock)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    cipher = TokenCipher.from_b64_keyring({"k1": generate_encryption_key_b64()}, primary_kid="k1")
    ring_client = RingPartnerClient(
        http_client=httpx.AsyncClient(transport=fake_ring.as_httpx_transport()),
        base_backoff_sec=0.001,
    )
    app = create_app(
        admin_api_key="adm",
        internal_api_key="int",
        oauth_state_ttl_sec=600.0,
        db=db,
        cipher=cipher,
        ring_client=ring_client,
        auth_config=RingAuthConfig(
            client_id="cid",
            client_secret="csec",
            redirect_uri="https://example.com/auth/ring/callback",
        ),
        clock=clock,
    )
    admin_headers = {"Authorization": "Bearer adm"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        # Expired state (>600s) is rejected
        r1 = await api.get(
            "/auth/ring/start", params={"home_id": "home_demo"}, headers=admin_headers
        )
        expired_state = r1.json()["state"]
        clock.advance(601.0)
        r_exp = await api.get(
            "/auth/ring/callback", params={"code": "staging_code_ok", "state": expired_state}
        )
        assert r_exp.status_code == 400

        # Fresh state succeeds once and cannot be replayed
        r2 = await api.get(
            "/auth/ring/start", params={"home_id": "home_demo"}, headers=admin_headers
        )
        fresh_state = r2.json()["state"]
        r_ok = await api.get(
            "/auth/ring/callback", params={"code": "staging_code_ok", "state": fresh_state}
        )
        assert r_ok.status_code == 200

        r_replay = await api.get(
            "/auth/ring/callback", params={"code": "staging_code_ok", "state": fresh_state}
        )
        assert r_replay.status_code == 400

    await ring_client.aclose()
    await db.dispose()


async def test_worker_skips_404_when_backend_debug_ui_disabled() -> None:
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    internal_key = "worker_secret"
    app = create_app(
        internal_api_key=internal_key,
        admin_api_key="admin_secret",
        enable_debug_ui=False,
        db=db,
        clock=clock,
    )
    queue = DurableJobQueue(is_postgres=False)
    async with db.session() as session, session.begin():
        await queue.enqueue_job(
            session,
            home_id="home_demo",
            camera_id="cam_living",
            job_type="motion_human",
            payload={"timestamp": clock.now_ms()},
            now_ms=clock.now_ms(),
        )

    home_cfg = HomeConfig(
        home_id="home_demo",
        display_name="Demo Apartment",
        cameras=[
            CameraConfig(
                camera_id="cam_living",
                home_id="home_demo",
                room_name="Living Room",
                provider=CameraProvider.RING_PARTNER,
                power_source=PowerSource.WIRED,
            )
        ],
    )
    pipeline = VisionPipeline(home_cfg, _DummyEngine())

    def _frames(_job: object) -> list[VideoFrame]:
        return [
            VideoFrame(
                image_bgr=np.full((120, 160, 3), 60, dtype=np.uint8),
                metadata=FrameMetadata(
                    camera_id="cam_living",
                    home_id="home_demo",
                    timestamp_ms=clock.now_ms(),
                    width=160,
                    height=120,
                    frame_index=0,
                    provider=CameraProvider.RING_PARTNER,
                    has_audio=False,
                ),
            )
        ]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        worker = VisionQueueWorker(
            db=db,
            pipeline=pipeline,
            frame_provider=_frames,
            backend_base_url="http://testserver",
            internal_api_key=internal_key,
            enable_debug_overlay=True,
            http_client=api,
            clock=clock,
        )
        summary = await worker.process_one_job()
        assert summary is not None
        assert summary.frames_processed == 1
        assert summary.final_camera_state == "ACTIVE"

    await db.dispose()


def test_debug_overlay_avoids_innerhtml_and_default_redirect_is_neutral(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert "innerHTML" not in DEBUG_LIVE_HTML
    assert "textContent" in DEBUG_LIVE_HTML
    assert "replaceChildren" in DEBUG_LIVE_HTML

    monkeypatch.delenv("RING_REDIRECT_URI", raising=False)
    cfg = _default_auth_config()
    assert cfg.redirect_uri == "http://localhost:8080/auth/ring/callback"
    assert "fly.dev" not in cfg.redirect_uri
