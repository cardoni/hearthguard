"""End-to-end MVP integration tests for session discovery, live video ingestion, drills, and dashboard acks."""

from __future__ import annotations

import base64

import httpx
import numpy as np
from eval.synthetic_scenarios import _make_pose, _person_det
from numpy.typing import NDArray

from hearthguard_backend.app import create_app
from hearthguard_core.clock import SimulatedClock
from hearthguard_core.crypto import TokenCipher, generate_encryption_key_b64
from hearthguard_core.db.session import DatabaseManager
from hearthguard_ring_client.auth import RingAuthConfig, compute_ring_account_link_nonce
from hearthguard_ring_client.fake_server import FakeRingPartnerServer, sign_ring_webhook
from hearthguard_ring_client.ring_partner import RingPartnerClient
from hearthguard_vision.inference.base import FrameInferenceResult
from hearthguard_vision.runtime import MultiHomeVisionRuntime


class _StandingPoseEngine:
    model_name = "test-standing-pose-engine"

    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        del frame_bgr, timestamp_ms
        bbox, pose = _make_pose(cx=0.50, foot_y=0.82, height=0.44, torso_angle_deg=3.0)
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose)],
            inference_ms=7.5,
            model_name=self.model_name,
        )


async def test_session_discovery_ring_launch_passkey_and_live_ingestion_worker() -> None:
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()

    cipher = TokenCipher.from_b64_keyring({"k1": generate_encryption_key_b64()}, primary_kid="k1")
    hmac_secret = "ring_wh_hmac_mvp_test"
    internal_key = "internal_mvp_key"
    admin_key = "admin_mvp_key"

    fake_ring = FakeRingPartnerServer(clock=clock)
    ring_http = httpx.AsyncClient(transport=fake_ring.as_httpx_transport())
    ring_client = RingPartnerClient(
        rtsps_base_url="rtsps://127.0.0.1:65530",
        http_client=ring_http,
        max_retries=1,
        base_backoff_sec=0.01,
    )
    auth_cfg = RingAuthConfig(
        client_id="ring_cid_mvp",
        client_secret="ring_csec_mvp",
        redirect_uri="https://app.example.com/auth/ring/callback",
        scopes=["devices.read", "video.read"],
    )

    app = create_app(
        webhook_hmac_secret=hmac_secret,
        internal_api_key=internal_key,
        admin_api_key=admin_key,
        public_web_base_url="https://hearthguard.fly.dev",
        public_api_base_url="https://api.example.com",
        db=db,
        cipher=cipher,
        ring_client=ring_client,
        auth_config=auth_cfg,
        clock=clock,
    )

    backend_http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://backend.local",
    )
    vision_runtime = MultiHomeVisionRuntime(
        db=db,
        engine=_StandingPoseEngine(),
        ring_client=ring_client,
        cipher=cipher,
        auth_config=auth_cfg,
        backend_base_url="http://backend.local",
        internal_api_key=internal_key,
        http_client=backend_http,
        clock=clock,
        worker_id="vision-test-worker-1",
    )

    try:
        # 1. Fail-closed auth on new session & ingestion routes
        assert (await backend_http.get("/v1/auth/session")).status_code == 401
        assert (await backend_http.get("/v1/homes/h1/ingestion")).status_code == 401

        # 2. Ring one-way linking mints a 1-click Family Dashboard launch passkey (#token=hg_home_...)
        r_tok = await backend_http.post(
            "/auth/ring/token",
            json={"code": "ring_oneway_code_ok", "client_id": "ring_cid_mvp"},
        )
        assert r_tok.status_code == 200
        ring_acct_id = r_tok.json()["ring_account_id"]
        linked_home_id = r_tok.json()["home_id"]

        t_str = str(clock.now_ms())
        nonce = compute_ring_account_link_nonce(
            ring_account_id=ring_acct_id, time_str=t_str, hmac_secret=hmac_secret
        )
        r_done = await backend_http.post(
            "/auth/ring/link/complete",
            json={"nonce": nonce, "time": t_str},
            headers={"Accept": "application/json"},
        )
        assert r_done.status_code == 200
        dash_url: str = r_done.json()["dashboard_url"]
        assert dash_url.startswith("https://hearthguard.fly.dev/dashboard#token=hg_home_")
        family_token = dash_url.split("#token=", 1)[1]
        fam_headers = {"Authorization": f"Bearer {family_token}"}

        # 3. Zero-ID session discovery with the minted family passkey
        r_sess = await backend_http.get("/v1/auth/session", headers=fam_headers)
        assert r_sess.status_code == 200
        sess_json = r_sess.json()
        assert sess_json["principal"]["role"] == "family_admin"
        assert len(sess_json["homes"]) == 1
        assert sess_json["homes"][0]["home_id"] == linked_home_id
        assert sess_json["homes"][0]["ring_linked"] is True
        assert sess_json["homes"][0]["camera_count"] >= 1

        # Cross-tenant isolation: family passkey cannot read another home's ingestion
        assert (
            await backend_http.get("/v1/homes/some_other_home/ingestion", headers=fam_headers)
        ).status_code == 403

        # 4. Ring motion webhook -> MultiHomeVisionRuntime claims job, fetches snapshot, blurs faces, updates live feed
        cams_resp = await backend_http.get(
            f"/v1/homes/{linked_home_id}/cameras", headers=fam_headers
        )
        cam_id = str(cams_resp.json()["cameras"][0]["camera_id"])

        wh_payload = {
            "meta": {"request_id": "req_live_1"},
            "data": {
                "type": "motion_detected",
                "attributes": {
                    "source": cam_id,
                    "sub_type": "human",
                    "timestamp": clock.now_ms(),
                },
            },
        }
        wh_bytes, wh_sig = sign_ring_webhook(wh_payload, hmac_secret)
        r_wh = await backend_http.post(
            "/webhooks/ring", content=wh_bytes, headers={"X-Signature": wh_sig}
        )
        assert r_wh.status_code == 200
        assert r_wh.json()["job_id"] is not None

        await vision_runtime.record_heartbeat()
        summary = await vision_runtime.process_one_job()
        assert summary is not None
        assert summary.camera_id == cam_id
        assert summary.frames_processed == 1
        assert summary.final_camera_state == "ACTIVE"

        r_ing = await backend_http.get(f"/v1/homes/{linked_home_id}/ingestion", headers=fam_headers)
        assert r_ing.status_code == 200
        ing = r_ing.json()
        assert ing["worker_health"]["vision"]["online"] is True
        assert ing["queue_counts"]["DONE"] >= 1
        assert len(ing["live_frames"]) == 1
        jpeg_raw = base64.b64decode(ing["live_frames"][0]["overlay_jpeg_b64"])
        assert jpeg_raw[:2] == b"\xff\xd8"
        assert len(ing["recent_telemetry"]) >= 1
    finally:
        await vision_runtime.aclose()
        await backend_http.aclose()
        await ring_http.aclose()
        await db.dispose()


async def test_fall_drill_simulation_dashboard_incident_ack_and_care_crud() -> None:
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()

    app = create_app(
        webhook_hmac_secret="wh_s",
        internal_api_key="int_s",
        admin_api_key="adm_s",
        db=db,
        clock=clock,
    )
    adm = {"Authorization": "Bearer adm_s"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        # 1. Create home + update settings
        r_home = await api.post(
            "/v1/homes",
            json={"display_name": "Oak Street Residence", "timezone": "America/Los_Angeles"},
            headers=adm,
        )
        assert r_home.status_code == 201
        hid = r_home.json()["home_id"]

        r_upd = await api.put(
            f"/v1/homes/{hid}",
            json={"display_name": "Oak Street Main", "timezone": "America/New_York"},
            headers=adm,
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["display_name"] == "Oak Street Main"

        # 2. Contact & Caregiver Schedule add + delete
        r_c = await api.post(
            f"/v1/homes/{hid}/contacts",
            json={"display_name": "Responder 1", "phone_e164": "+15550199", "priority_order": 1},
            headers=adm,
        )
        assert r_c.status_code == 201
        cid = r_c.json()["contact_id"]

        r_s = await api.post(
            f"/v1/homes/{hid}/schedules",
            json={
                "label": "Morning Aide",
                "days_of_week": [0, 2, 4],
                "start_local_hhmm": "09:00",
                "end_local_hhmm": "11:00",
            },
            headers=adm,
        )
        assert r_s.status_code == 201
        sid = r_s.json()["schedule_id"]

        # 3. Run end-to-end fall_drill -> opens IncidentRow -> inspect & ack via dashboard endpoints
        r_sim = await api.post(
            f"/v1/homes/{hid}/simulate",
            json={"scenario": "fall_drill"},
            headers=adm,
        )
        assert r_sim.status_code == 200
        assert r_sim.json()["status"] == "DONE"

        r_incs = await api.get(f"/v1/homes/{hid}/incidents", headers=adm)
        assert r_incs.status_code == 200
        incidents = r_incs.json()["incidents"]
        assert len(incidents) == 1
        inc_id = incidents[0]["incident_id"]
        assert incidents[0]["status"] == "OPEN"

        r_det = await api.get(f"/v1/homes/{hid}/incidents/{inc_id}", headers=adm)
        assert r_det.status_code == 200
        assert len(r_det.json()["blurred_frames_b64"]) >= 1

        r_ack = await api.post(
            f"/v1/homes/{hid}/incidents/{inc_id}/ack",
            json={"action": "false_alarm"},
            headers=adm,
        )
        assert r_ack.status_code == 200
        assert r_ack.json()["status"] == "FALSE_ALARM"

        # 4. On-demand digest generation + delete contact/schedule
        r_dig = await api.post(f"/v1/homes/{hid}/digests/generate", headers=adm)
        assert r_dig.status_code == 200
        assert "summary_text" in r_dig.json()

        assert (await api.delete(f"/v1/homes/{hid}/contacts/{cid}", headers=adm)).status_code == 200
        assert (
            await api.delete(f"/v1/homes/{hid}/schedules/{sid}", headers=adm)
        ).status_code == 200

    await db.dispose()


async def test_ring_303_redirect_history_snapshot_whep_and_drill_isolation() -> None:
    import cv2

    clock = SimulatedClock(start_ms=1_764_460_800_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()

    cipher = TokenCipher.from_b64_keyring({"k1": generate_encryption_key_b64()}, primary_kid="k1")
    hmac_secret = "ring_wh_hmac_303_test"
    fake_ring = FakeRingPartnerServer(clock=clock)
    fake_ring.enforce_waf_headers = True  # Require User-Agent + Hardware_Id on every Ring call
    fake_ring.snapshot_mode = "history_only"  # 404 at now_ms; 303 -> /v1/download on history clip

    ring_http = httpx.AsyncClient(transport=fake_ring.as_httpx_transport())
    ring_client = RingPartnerClient(
        rtsps_base_url="rtsps://127.0.0.1:65530",
        http_client=ring_http,
        max_retries=1,
        base_backoff_sec=0.01,
    )
    auth_cfg = RingAuthConfig(
        client_id="ring_cid_mvp",
        client_secret="ring_csec_mvp",
        redirect_uri="https://app.example.com/auth/ring/callback",
        scopes=["devices.read", "video.read"],
    )
    app = create_app(
        webhook_hmac_secret=hmac_secret,
        internal_api_key="int_303",
        admin_api_key="adm_303",
        public_web_base_url="https://hearthguard.fly.dev",
        db=db,
        cipher=cipher,
        ring_client=ring_client,
        auth_config=auth_cfg,
        clock=clock,
    )
    adm = {"Authorization": "Bearer adm_303"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://backend.local"
    ) as api:
        r_tok = await api.post(
            "/auth/ring/token",
            json={"code": "ring_oneway_code_ok", "client_id": "ring_cid_mvp"},
        )
        assert r_tok.status_code == 200
        ring_acct_id = r_tok.json()["ring_account_id"]
        hid = r_tok.json()["home_id"]
        t_str = str(clock.now_ms())
        nonce = compute_ring_account_link_nonce(
            ring_account_id=ring_acct_id, time_str=t_str, hmac_secret=hmac_secret
        )
        assert (
            await api.post(
                "/auth/ring/link/complete",
                json={"nonce": nonce, "time": t_str},
                headers={"Accept": "application/json"},
            )
        ).status_code == 200

        cams = (await api.get(f"/v1/homes/{hid}/cameras", headers=adm)).json()["cameras"]
        cam_id = str(cams[0]["camera_id"])

        # Seed real Ring Event History row (`type: history-events`, `attributes.start` / `end`)
        fake_ring.history_events[cam_id] = [
            {
                "type": "history-events",
                "id": "hist_real_01",
                "attributes": {
                    "event_type": "motion",
                    "is_third_party_reviewed": False,
                    "start": clock.now_ms() - 120_000,
                    "end": clock.now_ms() - 95_000,
                },
            }
        ]

        # 1. Probe camera -> 404 at now_ms falls back to history event -> follows 303 redirect -> saves real frame
        r_probe = await api.post(f"/v1/homes/{hid}/cameras/{cam_id}/probe", headers=adm)
        assert r_probe.status_code == 200
        pj = r_probe.json()
        assert pj["has_live_frame"] is True
        assert pj["live_frame"]["source_kind"] == "history_snapshot"

        # 2. Running synthetic drill stays isolated to cam_demo_* and never pollutes real Ring camera list or frame
        r_sim = await api.post(
            f"/v1/homes/{hid}/simulate", json={"scenario": "walk_through"}, headers=adm
        )
        assert r_sim.status_code == 200
        assert r_sim.json()["camera_id"].startswith("cam_demo_")
        cams_after = (await api.get(f"/v1/homes/{hid}/cameras", headers=adm)).json()["cameras"]
        assert all(c["provider"] == "ring_partner" for c in cams_after)

        # 3. Video-only WHEP live stream rejects audio SDP (CA §632), opens video SDP, and closes cleanly
        r_bad_whep = await api.post(
            f"/v1/homes/{hid}/cameras/{cam_id}/whep",
            json={
                "offer_sdp": "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
            },
            headers=adm,
        )
        assert r_bad_whep.status_code == 400

        r_whep = await api.post(
            f"/v1/homes/{hid}/cameras/{cam_id}/whep",
            json={"offer_sdp": "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n"},
            headers=adm,
        )
        assert r_whep.status_code == 200
        session_url = r_whep.json()["session_url"]
        assert "m=video" in r_whep.json()["answer_sdp"]
        assert len(fake_ring.open_whep_sessions) == 1

        # Refuses off-host session_url to protect Ring Bearer token
        r_evil_del = await api.request(
            "DELETE",
            f"/v1/homes/{hid}/cameras/{cam_id}/whep",
            json={"session_url": "https://evil.example.com/steal"},
            headers=adm,
        )
        assert r_evil_del.status_code == 400

        r_del = await api.request(
            "DELETE",
            f"/v1/homes/{hid}/cameras/{cam_id}/whep",
            json={"session_url": session_url},
            headers=adm,
        )
        assert r_del.status_code == 200
        assert len(fake_ring.open_whep_sessions) == 0

        # 4. Live frame ingest runs VisionPipeline + face-blur and updates CameraLiveFrameRow
        ok, buf = cv2.imencode(".jpg", np.full((240, 320, 3), 120, dtype=np.uint8))
        assert ok
        frame_b64 = base64.b64encode(bytes(buf.tobytes())).decode("ascii")
        r_ing_frame = await api.post(
            f"/v1/homes/{hid}/cameras/{cam_id}/ingest-frame",
            json={"frame_jpeg_b64": f"data:image/jpeg;base64,{frame_b64}"},
            headers=adm,
        )
        assert r_ing_frame.status_code == 200
        assert r_ing_frame.json()["live_frame"]["source_kind"] == "whep_live_capture"

    await ring_http.aclose()
    await db.dispose()


async def test_vision_token_key_mismatch_diagnostics_and_standby_fallback() -> None:
    from hearthguard_core.db.models import VisionJobRow
    from hearthguard_core.db.queue import DurableJobQueue
    from hearthguard_vision.runtime import verify_vision_token_cipher

    clock = SimulatedClock(start_ms=1_764_460_800_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()

    backend_cipher = TokenCipher.from_b64_keyring(
        {"k1": generate_encryption_key_b64()}, primary_kid="k1"
    )
    mismatched_cipher = TokenCipher.from_b64_keyring(
        {"ephemeral": generate_encryption_key_b64()}, primary_kid="ephemeral"
    )
    hmac_secret = "ring_wh_hmac_mismatch_test"
    fake_ring = FakeRingPartnerServer(clock=clock)
    ring_http = httpx.AsyncClient(transport=fake_ring.as_httpx_transport())
    ring_client = RingPartnerClient(
        rtsps_base_url="rtsps://127.0.0.1:65530",
        http_client=ring_http,
        max_retries=1,
        base_backoff_sec=0.01,
    )
    auth_cfg = RingAuthConfig(
        client_id="ring_cid_mismatch",
        client_secret="ring_csec_mismatch",
        redirect_uri="https://app.example.com/auth/ring/callback",
        scopes=["devices.read", "video.read"],
    )
    app = create_app(
        webhook_hmac_secret=hmac_secret,
        internal_api_key="int_mismatch",
        admin_api_key="adm_mismatch",
        db=db,
        cipher=backend_cipher,
        ring_client=ring_client,
        auth_config=auth_cfg,
        clock=clock,
    )
    adm = {"Authorization": "Bearer adm_mismatch"}

    mismatched_vision = MultiHomeVisionRuntime(
        db=db,
        engine=_StandingPoseEngine(),
        ring_client=ring_client,
        cipher=mismatched_cipher,
        auth_config=auth_cfg,
        clock=clock,
        worker_id="vision-mismatched-1",
    )

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://backend.local"
        ) as api:
            r_tok = await api.post(
                "/auth/ring/token",
                json={"code": "ring_oneway_code_ok", "client_id": "ring_cid_mismatch"},
            )
            assert r_tok.status_code == 200
            ring_acct_id = r_tok.json()["ring_account_id"]
            hid = r_tok.json()["home_id"]
            t_str = str(clock.now_ms())
            nonce = compute_ring_account_link_nonce(
                ring_account_id=ring_acct_id, time_str=t_str, hmac_secret=hmac_secret
            )
            assert (
                await api.post(
                    "/auth/ring/link/complete",
                    json={"nonce": nonce, "time": t_str},
                    headers={"Accept": "application/json"},
                )
            ).status_code == 200

            cams = (await api.get(f"/v1/homes/{hid}/cameras", headers=adm)).json()["cameras"]
            cam_id = str(cams[0]["camera_id"])

            # 1. Startup verifier detects mismatched cipher and accepts matching backend cipher
            assert await verify_vision_token_cipher(db, mismatched_cipher) is not None
            assert await verify_vision_token_cipher(db, backend_cipher) is None

            # 2. If mismatched worker executes a job, it surfaces `token_key_mismatch` (not opaque `token_error`)
            queue = DurableJobQueue(is_postgres=False)
            async with db.session() as session, session.begin():
                bad_job_id = await queue.enqueue_job(
                    session,
                    home_id=hid,
                    camera_id=cam_id,
                    job_type="snapshot_watch",
                    payload={"requested_by": "dashboard_probe"},
                    now_ms=clock.now_ms(),
                )
            await mismatched_vision.process_one_job()
            await mismatched_vision.record_heartbeat()

            async with db.session() as session:
                bad_job = await session.get(VisionJobRow, bad_job_id)
            assert bad_job is not None
            assert bad_job.last_error is not None
            assert "token_key_mismatch" in bad_job.last_error
            assert "HEARTHGUARD_TOKEN_ENCRYPTION_KEYS" in bad_job.last_error

            # 3. Backend treats token_cipher_ok=False vision worker as offline and runs embedded fallback cleanly
            ing = (await api.get(f"/v1/homes/{hid}/ingestion", headers=adm)).json()
            assert ing["worker_health"]["vision"]["online"] is False
            assert ing["worker_health"]["vision"]["details"]["token_cipher_ok"] is False

            r_probe = await api.post(f"/v1/homes/{hid}/cameras/{cam_id}/probe", headers=adm)
            assert r_probe.status_code == 200
            pj = r_probe.json()
            assert pj["has_live_frame"] is True
            assert pj["locked_by"] == "backend-fallback-vision"
    finally:
        await mismatched_vision.aclose()
        await ring_http.aclose()
        await db.dispose()


async def test_ring_client_retries_transient_connect_error_on_whep() -> None:
    attempts = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError(
                "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
                "Hostname mismatch, certificate is not valid for 'api.amazonvision.com'."
            )
        return httpx.Response(
            201,
            headers={"Location": "/v1/devices/cam_1/media/streaming/whep/sessions/sess_ok"},
            text="v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=sendonly\r\n",
            request=request,
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    ring_client = RingPartnerClient(
        http_client=http_client,
        max_retries=2,
        base_backoff_sec=0.001,
    )
    try:
        sess = await ring_client.create_whep_session(
            "tok_live_123",
            "cam_1",
            offer_sdp="v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=recvonly\r\n",
        )
        assert attempts == 2
        assert sess.session_url.endswith("/whep/sessions/sess_ok")
        assert "m=video" in sess.answer_sdp
    finally:
        await http_client.aclose()


async def test_vision_telemetry_delivery_failure_buffers_incident_and_syncs_ack() -> None:
    import pytest

    from hearthguard_core.db.models import CameraLiveFrameRow, CameraRow, HomeRow
    from hearthguard_core.db.queue import DurableJobQueue
    from hearthguard_core.schemas import CameraState

    clock = SimulatedClock(start_ms=1_764_460_800_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    cipher = TokenCipher.from_b64_keyring({"k1": generate_encryption_key_b64()}, primary_kid="k1")
    internal_key = "int_tel_buf_key"
    admin_key = "adm_tel_buf_key"

    app = create_app(
        webhook_hmac_secret="wh_tel_buf",
        internal_api_key=internal_key,
        admin_api_key=admin_key,
        db=db,
        cipher=cipher,
        clock=clock,
    )
    real_transport = httpx.ASGITransport(app=app)
    fail_delivery = True

    class _FlakyBackendTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if fail_delivery and request.url.path == "/v1/telemetry":
                raise httpx.ConnectError("All connection attempts failed")
            return await real_transport.handle_async_request(request)

    flaky_http = httpx.AsyncClient(
        transport=_FlakyBackendTransport(), base_url="http://backend.local"
    )
    api_http = httpx.AsyncClient(transport=real_transport, base_url="http://backend.local")
    fake_ring = FakeRingPartnerServer(clock=clock)
    ring_http = httpx.AsyncClient(transport=fake_ring.as_httpx_transport())
    ring_client = RingPartnerClient(http_client=ring_http)
    auth_cfg = RingAuthConfig(
        client_id="cid_tel",
        client_secret="csec_tel",
        redirect_uri="https://app.example.com/auth/ring/callback",
    )
    vision = MultiHomeVisionRuntime(
        db=db,
        engine=_StandingPoseEngine(),
        ring_client=ring_client,
        cipher=cipher,
        auth_config=auth_cfg,
        backend_base_url="http://backend.local",
        internal_api_key=internal_key,
        http_client=flaky_http,
        clock=clock,
        worker_id="vision-flaky-1",
    )
    adm = {"Authorization": f"Bearer {admin_key}"}
    try:
        now_ms = clock.now_ms()
        async with db.session() as session, session.begin():
            session.add(
                HomeRow(
                    home_id="h_tel",
                    display_name="Tel Test Home",
                    created_at_ms=now_ms,
                    updated_at_ms=now_ms,
                )
            )
            session.add(
                CameraRow(
                    camera_id="cam_tel_1",
                    home_id="h_tel",
                    room_name="Living Room",
                    provider="ring_partner",
                    created_at_ms=now_ms,
                    updated_at_ms=now_ms,
                )
            )
            queue = DurableJobQueue(is_postgres=False)
            await queue.enqueue_job(
                session,
                home_id="h_tel",
                camera_id="cam_tel_1",
                job_type="synthetic_demo",
                payload={"scenario": "fall_drill"},
                now_ms=now_ms,
            )

        # 1. When backend /v1/telemetry is unreachable, job raises, incident event stays buffered,
        #    and no phantom INCIDENT live overlay is written to Postgres before delivery succeeds.
        with pytest.raises(httpx.ConnectError):
            await vision.process_one_job()

        assert len(vision._pending_telemetry) >= 1
        async with db.session() as session:
            lf_before = await session.get(CameraLiveFrameRow, "cam_tel_1")
        assert lf_before is None
        incs_before = (await api_http.get("/v1/homes/h_tel/incidents", headers=adm)).json()[
            "incidents"
        ]
        assert len(incs_before) == 0

        # 2. Once backend is reachable, flushing pending telemetry creates the real IncidentRow.
        fail_delivery = False
        delivered = await vision.flush_pending_telemetry()
        assert delivered >= 1
        assert len(vision._pending_telemetry) == 0

        incs_after = (await api_http.get("/v1/homes/h_tel/incidents", headers=adm)).json()[
            "incidents"
        ]
        assert len(incs_after) == 1
        inc_id = incs_after[0]["incident_id"]
        assert incs_after[0]["status"] == "OPEN"

        # Simulate persisted INCIDENT overlay while open
        await vision._persist_live_overlay(
            camera_id="cam_tel_1",
            home_id="h_tel",
            camera_state="INCIDENT",
            person_count=1,
            inference_ms=5.0,
            source_kind="rtsps_live",
            overlay_jpeg_b64="dGVzdA==",
            now_ms=clock.now_ms(),
        )

        # 3. Acknowledging the incident clears the live overlay INCIDENT badge and resets vision's state machine.
        r_ack = await api_http.post(
            f"/v1/homes/h_tel/incidents/{inc_id}/ack",
            json={"action": "false_alarm"},
            headers=adm,
        )
        assert r_ack.status_code == 200

        async with db.session() as session:
            lf_after = await session.get(CameraLiveFrameRow, "cam_tel_1")
        assert lf_after is not None
        assert lf_after.camera_state == "ACTIVE"

        pipeline = await vision._sync_home_pipeline("h_tel")
        assert pipeline.cameras["cam_tel_1"].state_machine.state == CameraState.ACTIVE
    finally:
        await vision.aclose()
        await flaky_http.aclose()
        await api_http.aclose()
        await ring_http.aclose()
        await db.dispose()


async def test_history_snapshot_dedup_and_dual_stack_socket_binding() -> None:
    import cv2

    from hearthguard_backend.server import _bind_dual_stack_socket
    from hearthguard_core.schemas import PowerSource
    from hearthguard_ring_client.transports import PowerAwareSnapshotProvider

    clock = SimulatedClock(start_ms=1_764_460_800_000)
    ok, buf = cv2.imencode(".jpg", np.full((120, 160, 3), 88, dtype=np.uint8))
    assert ok
    fixed_hist_jpeg = bytes(buf.tobytes())
    ev_start = clock.now_ms() - 60_000
    ev_end = clock.now_ms() - 40_000

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/events"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "type": "history-events",
                            "id": "hist_dedup_01",
                            "attributes": {
                                "event_type": "motion",
                                "start": ev_start,
                                "end": ev_end,
                            },
                        }
                    ]
                },
                request=request,
            )
        if request.url.path.endswith("/media/image/download"):
            import json as _json

            ts = int(_json.loads(request.content.decode("utf-8")).get("timestamp") or 0)
            if ev_start <= ts <= ev_end:
                return httpx.Response(
                    200,
                    content=fixed_hist_jpeg,
                    headers={"Content-Type": "image/jpeg"},
                    request=request,
                )
            return httpx.Response(404, json={"error": "no_recording_at_now"}, request=request)
        return httpx.Response(404, request=request)

    ring_http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    ring_client = RingPartnerClient(http_client=ring_http)
    provider = PowerAwareSnapshotProvider(ring_client=ring_client, rtsps_probe_fn=None)
    try:
        first = await provider.fetch_watch_snapshot(
            access_token="tok_dedup",
            device_id="cam_hist_dedup",
            home_id="h1",
            power_source=PowerSource.WIRED,
            timestamp_ms=clock.now_ms(),
            force_live_probe=False,
        )
        assert first.frame is not None
        assert first.is_fresh is True
        assert first.source_kind == "history_snapshot"

        # Second background watch poll with the exact same unchanged historical JPEG must not treat it as fresh
        second = await provider.fetch_watch_snapshot(
            access_token="tok_dedup",
            device_id="cam_hist_dedup",
            home_id="h1",
            power_source=PowerSource.WIRED,
            timestamp_ms=clock.now_ms() + 15_000,
            force_live_probe=False,
        )
        assert second.frame is None
        assert second.is_fresh is False

        # Manual probe still gets the cached_snapshot preview cleanly
        third = await provider.fetch_watch_snapshot(
            access_token="tok_dedup",
            device_id="cam_hist_dedup",
            home_id="h1",
            power_source=PowerSource.WIRED,
            timestamp_ms=clock.now_ms() + 30_000,
            force_live_probe=True,
        )
        assert third.frame is not None
        assert third.is_fresh is False
        assert third.source_kind == "cached_snapshot"
    finally:
        await ring_http.aclose()

    sock = _bind_dual_stack_socket(0)
    try:
        assert sock.getsockname()[1] > 0
    finally:
        sock.close()
