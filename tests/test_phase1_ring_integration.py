"""Phase 1 end-to-end integration tests against FakeRingPartnerServer.

Verifies every Phase 1 acceptance criterion:
- Dual-mode PKCE OAuth linking -> encrypted tokens + device discovery (wired vs battery warnings).
- Tampered webhook signature rejected with 401; valid webhook deduped & enqueued atomically.
- Durable `VisionQueueWorker` claims job, triggers ACTIVE on human walking into frame, persists
  ADR-005 telemetry, and publishes face-blurred live pose overlay to `/debug/live` & `/debug/snapshot`.
- PowerAwareSnapshotProvider stale-frame detection -> RTSPS micro-probe (wired) vs throttle (battery).
- HistoryEventPoller fallback, 429 Retry-After backoff, video-only SDP/RTSPS enforcement, nonce HMAC.
"""

from __future__ import annotations

import httpx
import numpy as np
import pytest
from eval.synthetic_scenarios import _make_pose, _person_det
from numpy.typing import NDArray
from sqlalchemy import select

from hearthguard_backend.app import create_app
from hearthguard_core.clock import SimulatedClock
from hearthguard_core.config import CameraConfig, HomeConfig
from hearthguard_core.crypto import TokenCipher, generate_encryption_key_b64
from hearthguard_core.db.models import CameraRow, RingAccountRow, TelemetryEventRow
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import (
    CameraProvider,
    FrameMetadata,
    PowerSource,
)
from hearthguard_ring_client.auth import (
    RingAuthConfig,
    RingAuthError,
    RingInitiatedLinkingStrategy,
    compute_ring_account_link_nonce,
    compute_ring_nonce_signature,
    generate_pkce_pair,
    verify_ring_account_link_nonce,
    verify_ring_nonce_signature,
)
from hearthguard_ring_client.fake_server import FakeRingPartnerServer, sign_ring_webhook
from hearthguard_ring_client.ring_partner import RingPartnerClient, RtspsAuthStrategy
from hearthguard_ring_client.source import VideoFrame, VideoOnlyViolationError
from hearthguard_ring_client.transports import (
    HistoryEventPoller,
    PowerAwareSnapshotProvider,
    build_rtsps_open_spec,
    build_video_only_whep_sdp_offer,
)
from hearthguard_vision.inference.base import FrameInferenceResult
from hearthguard_vision.pipeline import VisionPipeline
from hearthguard_vision.worker import VisionQueueWorker


class _StandingHumanEngine:
    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        del frame_bgr, timestamp_ms
        bbox, pose = _make_pose(cx=0.50, foot_y=0.80, height=0.44, torso_angle_deg=2.0)
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose)],
            inference_ms=11.4,
            model_name="phase1_test_engine",
        )


async def test_phase1_e2e_oauth_webhook_worker_and_live_debug_overlay() -> None:
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    hmac_secret = "staging_hmac_secret_key"
    internal_api_key = "staging_internal_api_key"
    admin_api_key = "staging_admin_api_key"
    admin_headers = {"Authorization": f"Bearer {admin_api_key}"}
    fake_ring = FakeRingPartnerServer(clock=clock)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    cipher = TokenCipher.from_b64_keyring({"k1": generate_encryption_key_b64()}, primary_kid="k1")
    ring_client = RingPartnerClient(
        http_client=httpx.AsyncClient(transport=fake_ring.as_httpx_transport()),
        base_backoff_sec=0.001,
    )
    auth_cfg = RingAuthConfig(
        client_id="ring_client_123",
        client_secret="ring_secret_456",
        redirect_uri="https://example.com/auth/ring/callback",
    )
    app = create_app(
        webhook_hmac_secret=hmac_secret,
        internal_api_key=internal_api_key,
        admin_api_key=admin_api_key,
        enable_debug_ui=True,
        db=db,
        cipher=cipher,
        ring_client=ring_client,
        auth_config=auth_cfg,
        clock=clock,
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
        # 1. Start & complete PKCE S256 OAuth linking -> auto-discovers cameras + warnings
        r_start = await api.get(
            "/auth/ring/start",
            params={"home_id": "home_demo"},
            headers=admin_headers,
        )
        assert r_start.status_code == 200
        state = r_start.json()["state"]
        assert "code_challenge_method=S256" in r_start.json()["authorize_url"]

        r_cb = await api.get(
            "/auth/ring/callback", params={"code": "staging_code_ok", "state": state}
        )
        assert r_cb.status_code == 200
        linked = r_cb.json()
        assert linked["ring_account_id"] == "ring_acct_demo_01"
        assert len(linked["cameras"]) == 2

        # Verify camera list surfaced battery + disabled-motion onboarding warnings
        r_cams = await api.get("/v1/homes/home_demo/cameras", headers=admin_headers)
        assert r_cams.status_code == 200
        cams_by_id = {c["camera_id"]: c for c in r_cams.json()["cameras"]}
        assert cams_by_id["ring_cam_living_01"]["power_source"] == "wired"
        assert cams_by_id["ring_cam_living_01"]["warnings"] == []
        assert cams_by_id["ring_cam_hall_batt_02"]["power_source"] == "battery"
        assert len(cams_by_id["ring_cam_hall_batt_02"]["warnings"]) >= 2

        # 2. Tampered webhook signature rejected with 401
        motion_payload = {
            "request_id": "req_human_walk_001",
            "type": "motion_detected",
            "source": "ring_cam_living_01",
            "timestamp": clock.now_ms(),
            "attributes": {"sub_type": "human"},
        }
        raw_body, valid_sig = sign_ring_webhook(motion_payload, hmac_secret)
        r_bad = await api.post(
            "/webhooks/ring", content=raw_body, headers={"X-Signature": "sha256=deadbeef"}
        )
        assert r_bad.status_code == 401

        # 3. Valid webhook accepted & enqueued; duplicate request_id ignored
        r_ok = await api.post(
            "/webhooks/ring", content=raw_body, headers={"X-Signature": valid_sig}
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["status"] == "accepted"
        assert r_ok.json()["job_id"] is not None

        r_dup = await api.post(
            "/webhooks/ring", content=raw_body, headers={"X-Signature": valid_sig}
        )
        assert r_dup.status_code == 200
        assert r_dup.json()["status"] == "duplicate_ignored"

        # 4. VisionQueueWorker claims durable job -> triggers ACTIVE + live pose overlay!
        home_cfg = HomeConfig(
            home_id="home_demo",
            display_name="Demo Apartment",
            cameras=[
                CameraConfig(
                    camera_id="ring_cam_living_01",
                    home_id="home_demo",
                    room_name="Living Room Indoor Cam",
                    provider=CameraProvider.RING_PARTNER,
                    power_source=PowerSource.WIRED,
                )
            ],
        )
        pipeline = VisionPipeline(home_cfg, _StandingHumanEngine())

        def _fake_frames(_job: object) -> list[VideoFrame]:
            img = np.full((180, 240, 3), 65, dtype=np.uint8)
            return [
                VideoFrame(
                    image_bgr=img,
                    metadata=FrameMetadata(
                        camera_id="ring_cam_living_01",
                        home_id="home_demo",
                        timestamp_ms=clock.now_ms() + i * 200,
                        width=240,
                        height=180,
                        frame_index=i,
                        provider=CameraProvider.RING_PARTNER,
                        has_audio=False,
                    ),
                )
                for i in range(3)
            ]

        worker = VisionQueueWorker(
            db=db,
            pipeline=pipeline,
            frame_provider=_fake_frames,
            backend_base_url="http://testserver",
            internal_api_key=internal_api_key,
            enable_debug_overlay=True,
            http_client=api,
            clock=clock,
        )
        summary = await worker.process_one_job()
        assert summary is not None
        assert summary.frames_processed == 3
        assert summary.final_camera_state == "ACTIVE"
        # Queue is now drained
        assert await worker.process_one_job() is None

        # 5. Live debug pose overlay UI serves JPEG & metadata cleanly when authenticated
        r_html = await api.get("/debug/live", headers=admin_headers)
        assert r_html.status_code == 200 and "Live Pose Overlay Debug" in r_html.text

        r_debug_cams = await api.get("/debug/cameras", headers=admin_headers)
        assert r_debug_cams.status_code == 200
        assert r_debug_cams.json()["cameras"][0]["camera_state"] == "ACTIVE"
        assert r_debug_cams.json()["cameras"][0]["person_count"] == 1

        r_snap = await api.get("/debug/snapshot/ring_cam_living_01", headers=admin_headers)
        assert r_snap.status_code == 200
        assert r_snap.headers["content-type"] == "image/jpeg"
        assert r_snap.content[:2] == b"\xff\xd8"

        # Telemetry persisted in DB
        async with db.session() as session:
            rows = (await session.execute(select(TelemetryEventRow))).scalars().all()
            assert len(rows) >= 1

    await ring_client.aclose()
    await db.dispose()


async def test_power_aware_snapshot_history_poller_backoff_and_video_only_transports() -> None:
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    fake_ring = FakeRingPartnerServer(clock=clock)
    access_token, _ = fake_ring.seed_account("ring_acct_01")
    ring_client = RingPartnerClient(
        http_client=httpx.AsyncClient(transport=fake_ring.as_httpx_transport()),
        base_backoff_sec=0.001,
    )

    try:
        # 1. Verify HTTP 429 + Retry-After backoff recovers cleanly
        fake_ring.inject_429_remaining = 2
        cams = await ring_client.list_devices(access_token)
        assert len(cams) == 2

        # 2. PowerAwareSnapshotProvider: fresh download -> stale detection -> wired RTSPS micro-probe -> battery throttle
        probe_calls: list[str] = []

        async def _fake_rtsps_probe(url: str, _tok: str, ts_ms: int) -> VideoFrame:
            probe_calls.append(url)
            return VideoFrame(
                image_bgr=np.zeros((64, 64, 3), dtype=np.uint8),
                metadata=FrameMetadata(
                    camera_id="ring_cam_living_01",
                    home_id="home_demo",
                    timestamp_ms=ts_ms,
                    width=64,
                    height=64,
                    frame_index=0,
                    provider=CameraProvider.RING_PARTNER,
                    has_audio=False,
                ),
            )

        provider = PowerAwareSnapshotProvider(
            ring_client=ring_client, rtsps_probe_fn=_fake_rtsps_probe
        )

        # Fresh image_download works directly
        fake_ring.snapshot_mode = "fresh"
        s1 = await provider.fetch_watch_snapshot(
            access_token=access_token,
            device_id="ring_cam_living_01",
            home_id="home_demo",
            power_source=PowerSource.WIRED,
            timestamp_ms=clock.now_ms(),
        )
        assert s1.is_fresh and s1.source_kind == "image_download"
        assert len(probe_calls) == 0

        # Stale cloud thumbnail triggers 1-keyframe RTSPS micro-probe on WIRED camera
        fake_ring.snapshot_mode = "stale"
        # First stale establishes hash; second identical stale triggers fallback
        await provider.fetch_watch_snapshot(
            access_token=access_token,
            device_id="ring_cam_living_01",
            home_id="home_demo",
            power_source=PowerSource.WIRED,
            timestamp_ms=clock.now_ms() + 30_000,
        )
        s_stale = await provider.fetch_watch_snapshot(
            access_token=access_token,
            device_id="ring_cam_living_01",
            home_id="home_demo",
            power_source=PowerSource.WIRED,
            timestamp_ms=clock.now_ms() + 60_000,
        )
        assert s_stale.is_fresh and s_stale.source_kind == "rtsps_micro_probe"
        assert len(probe_calls) == 1

        # Idle 404 on BATTERY camera refuses micro-probe (battery_throttled)
        fake_ring.snapshot_mode = "idle_404"
        s_batt = await provider.fetch_watch_snapshot(
            access_token=access_token,
            device_id="ring_cam_hall_batt_02",
            home_id="home_demo",
            power_source=PowerSource.BATTERY,
            timestamp_ms=clock.now_ms() + 90_000,
        )
        assert not s_batt.is_fresh and s_batt.source_kind == "battery_throttled"
        assert len(probe_calls) == 1  # No extra probe triggered

        # 3. HistoryEventPoller fallback deduplicates via high-water mark
        fake_ring.history_events["ring_cam_living_01"] = [
            {
                "id": "ev_1",
                "type": "motion_detected",
                "attributes": {"sub_type": "motion", "timestamp": 1000},
            },
            {
                "id": "ev_2",
                "type": "motion_detected",
                "attributes": {"sub_type": "human", "timestamp": 2000},
            },
        ]
        poller = HistoryEventPoller(ring_client)
        t1 = await poller.poll_human_triggers(
            access_token=access_token, device_id="ring_cam_living_01", home_id="home_demo"
        )
        assert len(t1) == 1 and t1[0].request_id == "history:ev_2"
        # Second poll with no new events returns empty list
        t2 = await poller.poll_human_triggers(
            access_token=access_token, device_id="ring_cam_living_01", home_id="home_demo"
        )
        assert t2 == []

        # 4. Video-only WHEP & RTSPS enforcement (CA Penal Code §632) + Ring nonce signature
        offer_ok = build_video_only_whep_sdp_offer()
        sess = await ring_client.create_whep_session(
            access_token, "ring_cam_living_01", offer_sdp=offer_ok
        )
        assert sess.session_url.endswith(next(iter(fake_ring.open_whep_sessions)))
        await ring_client.delete_whep_session(access_token, sess.session_url)
        assert not fake_ring.open_whep_sessions

        with pytest.raises(VideoOnlyViolationError):
            await ring_client.create_whep_session(
                access_token,
                "ring_cam_living_01",
                offer_sdp=offer_ok + "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n",
            )

        rtsps_url, opts = build_rtsps_open_spec(
            ring_client.build_rtsps_url("ring_cam_living_01"),
            access_token=access_token,
            strategy=RtspsAuthStrategy.BEARER_HEADER,
        )
        assert rtsps_url.startswith("rtsps://video.rtsp.amazonvision.com:322/")
        assert opts["allowed_media_types"] == "video"
        assert opts["rtsp_transport"] == "tcp"
        assert f"Bearer {access_token}" in opts["headers"]

        nonce_sig = compute_ring_nonce_signature("nonce_xyz", "hmac_key_1")
        assert "=" not in nonce_sig  # URL-safe Base64 without padding (§3)
        assert verify_ring_nonce_signature("nonce_xyz", nonce_sig, "hmac_key_1")
        assert not verify_ring_nonce_signature("nonce_xyz", "wrong", "hmac_key_1")
    finally:
        await ring_client.aclose()


async def test_phase1_ring_driven_oneway_account_linking_e2e() -> None:
    """Verify Ring Private/Public App one-way flow: POST /auth/ring/token -> GET /auth/ring/link -> /auth/ring/home."""
    clock = SimulatedClock(start_ms=1_771_130_906_289)
    hmac_secret = "staging_oneway_hmac_key"
    fake_ring = FakeRingPartnerServer(clock=clock)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    cipher = TokenCipher.from_b64_keyring({"k1": generate_encryption_key_b64()}, primary_kid="k1")
    ring_client = RingPartnerClient(
        http_client=httpx.AsyncClient(transport=fake_ring.as_httpx_transport()),
        base_backoff_sec=0.001,
    )
    auth_cfg = RingAuthConfig(
        client_id="ring_private_client_123",
        client_secret="ring_private_secret_456",
        redirect_uri="https://example.com/auth/ring/callback",
    )
    app = create_app(
        webhook_hmac_secret=hmac_secret,
        internal_api_key="int_key",
        admin_api_key="adm_key",
        public_web_base_url="https://app.example.com",
        public_api_base_url="https://api.example.com",
        db=db,
        cipher=cipher,
        ring_client=ring_client,
        auth_config=auth_cfg,
        clock=clock,
    )

    with pytest.raises(RingAuthError):
        RingInitiatedLinkingStrategy().build_authorize_url(auth_cfg, generate_pkce_pair())

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as api:
        # 1. Wrong client_id rejected (401); missing code rejected (400)
        r_bad_client = await api.post(
            "/auth/ring/token",
            data={"code": "ring_oneway_code_ok", "client_id": "wrong_client"},
        )
        assert r_bad_client.status_code == 401

        r_no_code = await api.post(
            "/auth/ring/token",
            data={"client_id": "ring_private_client_123"},
        )
        assert r_no_code.status_code == 400

        # 2. Valid Ring-driven POST /auth/ring/token exchanges code, resolves /v1/users/me;
        #    Ring withholds shared cameras (0 synced) until two-step app-integrations activation!
        r_tok = await api.post(
            "/auth/ring/token",
            data={"code": "ring_oneway_code_ok", "client_id": "ring_private_client_123"},
        )
        assert r_tok.status_code == 200
        tok_body = r_tok.json()
        assert tok_body["status"] == "ok"
        assert tok_body["mode"] == "ring_initiated"
        assert tok_body["ring_account_id"] == "ring_acct_oneway_01"
        assert tok_body["cameras_synced"] == 0
        assert tok_body["token_version"] == 1
        assert fake_ring.accounts["ring_acct_oneway_01"].integration_status == "pending"
        home_id = tok_body["home_id"]

        # Verify persisted linking_mode and encrypted tokens
        async with db.session() as session:
            acct_row = await session.get(RingAccountRow, "ring_acct_oneway_01")
            assert acct_row is not None
            assert acct_row.linking_mode == "ring_initiated"
            assert acct_row.home_id == home_id

        # 3. Single-use code replay rejected cleanly
        r_replay = await api.post(
            "/auth/ring/token",
            data={"code": "ring_oneway_code_ok", "client_id": "ring_private_client_123"},
        )
        assert r_replay.status_code == 400

        # 4. Re-linking the same Ring account reuses existing home_id and bumps token_version
        fake_ring.valid_ring_initiated_codes["ring_oneway_relink_02"] = "ring_acct_oneway_01"
        r_relink = await api.post(
            "/auth/ring/token",
            data={"code": "ring_oneway_relink_02", "client_id": "ring_private_client_123"},
        )
        assert r_relink.status_code == 200
        assert r_relink.json()["home_id"] == home_id
        assert r_relink.json()["token_version"] == 2

        # 5. GET /auth/ring/link verifies HMAC-SHA256 nonce + 600s window WITHOUT mutating Ring state
        time_str = str(clock.now_ms())
        valid_nonce = compute_ring_account_link_nonce(time_str, "ring_acct_oneway_01", hmac_secret)
        assert "=" not in valid_nonce
        assert verify_ring_account_link_nonce(
            nonce=valid_nonce,
            time_str=time_str,
            ring_account_id="ring_acct_oneway_01",
            hmac_secret=hmac_secret,
            now_ms=clock.now_ms(),
        )

        r_link_initial = await api.get(
            "/auth/ring/link",
            params={"nonce": valid_nonce, "time": time_str},
            headers={"Accept": "text/html"},
        )
        assert r_link_initial.status_code == 200
        assert r_link_initial.headers.get("cache-control") == "no-store"
        assert "innerHTML" not in r_link_initial.text
        assert 'action="/auth/ring/link/complete"' in r_link_initial.text
        assert fake_ring.accounts["ring_acct_oneway_01"].integration_status == "pending"

        # 6. POST /auth/ring/link/complete runs Ring POST + PATCH /v1/accounts/me/app-integrations -> Active + 2 cameras!
        r_complete = await api.post(
            "/auth/ring/link/complete",
            data={"nonce": valid_nonce, "time": time_str},
            headers={"Accept": "application/json"},
        )
        assert r_complete.status_code == 200
        assert r_complete.headers.get("cache-control") == "no-store"
        comp_body = r_complete.json()
        assert comp_body["status"] == "completed"
        assert comp_body["ring_account_id"] == "ring_acct_oneway_01"
        assert comp_body["home_id"] == home_id
        assert comp_body["camera_count"] == 2
        assert fake_ring.accounts["ring_acct_oneway_01"].integration_status == "completed"
        assert fake_ring.accounts["ring_acct_oneway_01"].claimed_account_identifier == home_id
        assert fake_ring.accounts["ring_acct_oneway_01"].claimed_nonce == valid_nonce

        # Idempotent retry (Ring POST returns 409 -> PATCH still completes cleanly & returns HTML)
        r_complete_html = await api.post(
            "/auth/ring/link/complete",
            data={"nonce": valid_nonce, "time": time_str},
            headers={"Accept": "text/html"},
        )
        assert r_complete_html.status_code == 200
        assert "Ring Account Active" in r_complete_html.text
        assert "Living Room Indoor Cam" in r_complete_html.text

        # HTML view escapes untrusted camera names cleanly
        async with db.session() as session, session.begin():
            cam_row = await session.get(CameraRow, "ring_cam_living_01")
            assert cam_row is not None
            cam_row.room_name = "<script>alert(1)</script> Living"

        r_link_html = await api.get(
            "/auth/ring/link",
            params={"nonce": valid_nonce, "time": time_str},
            headers={"Accept": "text/html"},
        )
        assert r_link_html.status_code == 200
        assert r_link_html.headers.get("cache-control") == "no-store"
        # Already completed -> renders Active directly without re-submitting spent nonce
        assert "Ring Account Active" in r_link_html.text
        assert 'action="/auth/ring/link/complete"' not in r_link_html.text
        assert "never automatically calls 911" in r_link_html.text
        assert "<script>alert(1)</script>" not in r_link_html.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt; Living" in r_link_html.text

        # Verify Ring JSON:API webhook envelope (`meta` + `data`) is parsed & enqueued
        jsonapi_webhook = {
            "meta": {
                "version": "1.1",
                "request_id": "req_jsonapi_001",
                "account_id": "ring_acct_oneway_01",
            },
            "data": {
                "id": "ring_cam_living_01_human_1796033413906",
                "type": "motion_detected",
                "attributes": {
                    "source": "ring_cam_living_01",
                    "source_type": "devices",
                    "timestamp": clock.now_ms(),
                    "sub_type": "human",
                    "component_ids": ["0"],
                },
            },
        }
        raw_ja, sig_ja = sign_ring_webhook(jsonapi_webhook, hmac_secret)
        r_ja = await api.post("/webhooks/ring", content=raw_ja, headers={"X-Signature": sig_ja})
        assert r_ja.status_code == 200
        assert r_ja.json()["status"] == "accepted"
        assert r_ja.json()["request_id"] == "req_jsonapi_001"
        assert r_ja.json()["job_id"] is not None

        r_link_json = await api.get(
            "/auth/ring/link",
            params={"nonce": valid_nonce, "time": time_str, "format": "json"},
        )
        assert r_link_json.status_code == 200
        assert r_link_json.headers.get("cache-control") == "no-store"
        assert r_link_json.json()["status"] == "completed"
        assert r_link_json.json()["ring_account_id"] == "ring_acct_oneway_01"
        assert r_link_json.json()["home_id"] == home_id
        assert r_link_json.json()["camera_count"] == 2

        # Tampered nonce & non-numeric timestamp rejected with 401
        r_bad_nonce = await api.get(
            "/auth/ring/link",
            params={"nonce": "tampered_nonce", "time": time_str},
        )
        assert r_bad_nonce.status_code == 401

        r_bad_complete = await api.post(
            "/auth/ring/link/complete",
            data={"nonce": "tampered_nonce", "time": time_str},
        )
        assert r_bad_complete.status_code == 401

        r_bad_time = await api.get(
            "/auth/ring/link",
            params={"nonce": valid_nonce, "time": "not_a_timestamp"},
        )
        assert r_bad_time.status_code == 401

        # Expired timestamp (>600s) rejected with 401
        clock.advance(601.0)
        r_expired = await api.get(
            "/auth/ring/link",
            params={"nonce": valid_nonce, "time": time_str},
        )
        assert r_expired.status_code == 401

        # 7. GET /auth/ring/home returns video-only + general-wellness landing page
        r_home = await api.get("/auth/ring/home")
        assert r_home.status_code == 200
        assert r_home.headers.get("cache-control") == "no-store"
        assert "Strictly video-only" in r_home.text
        assert "never automatically calls 911" in r_home.text
        assert "https://app.example.com" in r_home.text

    await ring_client.aclose()
    await db.dispose()
