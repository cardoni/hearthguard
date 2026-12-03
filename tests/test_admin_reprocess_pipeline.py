"""End-to-end tests for owner-only Platform Admin reprocessing, Dry-Run Diff -> Promote, and live preemption."""

from __future__ import annotations

import base64
import io
import json
import time
from datetime import UTC, datetime
from typing import Any

import av
import cv2
import httpx
import jwt
import numpy as np
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from numpy.typing import NDArray
from sqlalchemy import event, select

from hearthguard_backend.app import create_app
from hearthguard_backend.notifiers import FakeNotificationDispatcher
from hearthguard_backend.oauth_auth import OAuthConfig
from hearthguard_core.clock import SimulatedClock
from hearthguard_core.config import DetectionThresholds
from hearthguard_core.crypto import TokenCipher, generate_encryption_key_b64
from hearthguard_core.db.models import (
    AnalyzedMediaChunkRow,
    CameraRow,
    DailyDigestRow,
    HomeRow,
    IncidentRow,
    MediaAuditLogRow,
    RingAccountRow,
    TelemetryEventRow,
    UserAccountRow,
    VisionJobRow,
)
from hearthguard_core.db.queue import (
    JOB_PRIORITY_BACKFILL,
    JOB_PRIORITY_LIVE,
    DurableJobQueue,
)
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import (
    BoundingBox,
    CameraState,
    DownTier,
    Keypoint,
    ObjectDetection,
    Pose17,
    TelemetryEvent,
    TelemetryEventType,
)
from hearthguard_core.versions import get_summary_pipeline_version, get_vision_pipeline_version
from hearthguard_ring_client.auth import RingAuthConfig
from hearthguard_ring_client.ring_partner import RingPartnerClient
from hearthguard_vision.inference.base import COCO_PERSON_ID, FrameInferenceResult
from hearthguard_vision.runtime import MultiHomeVisionRuntime


def _encode_synthetic_mp4_bytes(num_frames: int = 8, fps: int = 4) -> bytes:
    buf = io.BytesIO()
    with av.open(buf, mode="w", format="mp4") as container:
        stream = container.add_stream("mpeg4", rate=fps)
        stream.width = 160
        stream.height = 120
        stream.pix_fmt = "yuv420p"
        for idx in range(num_frames):
            img = np.full((120, 160, 3), 50 + idx * 10, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(img, format="bgr24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return buf.getvalue()


class _StandingPersonEngine:
    model_name: str = "test-reprocess-standing-engine"

    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        del frame_bgr, timestamp_ms
        kps = tuple(Keypoint(x=0.5, y=0.22 + (i % 5) * 0.12, confidence=0.92) for i in range(17))
        det = ObjectDetection(
            class_id=COCO_PERSON_ID,
            class_name="person",
            confidence=0.93,
            bbox=BoundingBox(x1=0.40, y1=0.18, x2=0.60, y2=0.84),
            pose=Pose17(keypoints=kps),
        )
        return FrameInferenceResult(persons=[det], inference_ms=4.5, model_name=self.model_name)


def _mint_session_jwt(*, secret: str, user_id: str, email: str, now_sec: int) -> str:
    payload = {
        "typ": "hg_user_session",
        "sub": user_id,
        "email": email,
        "provider": "google",
        "iat": now_sec,
        "exp": now_sec + 3600,
    }
    encoded = str(jwt.encode(payload, secret, algorithm="HS256"))
    return f"hg_sess_{encoded}"


def _dummy_rsa_jwk() -> dict[str, Any]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict: dict[str, Any] = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(priv.public_key()))
    jwk_dict["kid"] = "k1"
    jwk_dict["alg"] = "RS256"
    return jwk_dict


@pytest.mark.asyncio
async def test_owner_only_authorization_blocks_other_super_admins_and_api_key() -> None:
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    now_sec = int(time.time())
    clock = SimulatedClock(start_ms=now_sec * 1000)
    secret = "test-owner-session-secret-32bytes"
    oauth_cfg = OAuthConfig(
        session_signing_secret=secret,
        bootstrap_admin_emails=("owner@example.com",),
        owner_admin_emails=("owner@example.com",),
    )

    async with db.session() as session, session.begin():
        session.add(
            UserAccountRow(
                user_id="u_owner",
                email="owner@example.com",
                display_name="Platform Owner",
                role="super_admin",
                org_id="family_default",
                home_id=None,
                enabled=True,
                created_at_ms=clock.now_ms(),
                updated_at_ms=clock.now_ms(),
            )
        )
        session.add(
            UserAccountRow(
                user_id="u_other_super",
                email="other-super@example.com",
                display_name="Other Super Admin",
                role="super_admin",
                org_id="family_default",
                home_id=None,
                enabled=True,
                created_at_ms=clock.now_ms(),
                updated_at_ms=clock.now_ms(),
            )
        )
        session.add(
            UserAccountRow(
                user_id="u_family",
                email="family@example.com",
                display_name="Family Admin",
                role="family_admin",
                org_id="family_default",
                home_id=None,
                enabled=True,
                created_at_ms=clock.now_ms(),
                updated_at_ms=clock.now_ms(),
            )
        )

    app = create_app(
        db=db,
        clock=clock,
        admin_api_key="raw-admin-api-key",
        internal_api_key="raw-internal-key",
        oauth_config=oauth_cfg,
        enable_background_tasks=False,
    )

    owner_tok = _mint_session_jwt(
        secret=secret, user_id="u_owner", email="owner@example.com", now_sec=now_sec
    )
    other_super_tok = _mint_session_jwt(
        secret=secret, user_id="u_other_super", email="other-super@example.com", now_sec=now_sec
    )
    family_tok = _mint_session_jwt(
        secret=secret, user_id="u_family", email="family@example.com", now_sec=now_sec
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Owner gets is_platform_owner=True and 200 on overview
        sess_owner = await client.get(
            "/v1/auth/session", headers={"Authorization": f"Bearer {owner_tok}"}
        )
        assert sess_owner.status_code == 200
        assert sess_owner.json()["principal"]["is_platform_owner"] is True

        ov_owner = await client.get(
            "/v1/admin/reprocess/overview", headers={"Authorization": f"Bearer {owner_tok}"}
        )
        assert ov_owner.status_code == 200
        assert ov_owner.json()["vision_pipeline_version"] == get_vision_pipeline_version()

        # Other super_admin, family_admin, and raw API key are all strictly blocked (403)
        for bad_tok in (other_super_tok, family_tok, "raw-admin-api-key"):
            sess = await client.get(
                "/v1/auth/session", headers={"Authorization": f"Bearer {bad_tok}"}
            )
            assert sess.status_code == 200
            assert sess.json()["principal"]["is_platform_owner"] is False

            ov = await client.get(
                "/v1/admin/reprocess/overview", headers={"Authorization": f"Bearer {bad_tok}"}
            )
            assert ov.status_code == 403

    await db.dispose()


@pytest.mark.asyncio
async def test_resummarize_dry_run_then_promote_is_strictly_silent_and_preserves_notified_at() -> (
    None
):
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    # 2026-12-02 21:00 UTC -> 13:00 America/Los_Angeles
    base_ms = int(datetime(2026, 12, 2, 21, 0, tzinfo=UTC).timestamp() * 1000)
    clock = SimulatedClock(start_ms=base_ms)
    notifier = FakeNotificationDispatcher()
    secret = "test-owner-session-secret-32bytes"
    oauth_cfg = OAuthConfig(
        session_signing_secret=secret,
        owner_admin_emails=("owner@example.com",),
    )

    async with db.session() as session, session.begin():
        session.add(
            UserAccountRow(
                user_id="u_owner",
                email="owner@example.com",
                display_name="Owner",
                role="super_admin",
                org_id="family_default",
                enabled=True,
                created_at_ms=base_ms,
                updated_at_ms=base_ms,
            )
        )
        session.add(
            HomeRow(
                home_id="home_sum",
                org_id="family_default",
                display_name="Oak Cottage",
                timezone="America/Los_Angeles",
                created_at_ms=base_ms - 86_400_000,
                updated_at_ms=base_ms,
            )
        )
        session.add(
            CameraRow(
                camera_id="cam_lr",
                home_id="home_sum",
                org_id="family_default",
                room_name="Living Room",
                online_status="online",
                created_at_ms=base_ms - 86_400_000,
                updated_at_ms=base_ms,
            )
        )
        # Seed a telemetry event from 10:15 AM local (18:15 UTC)
        ev_ms = int(datetime(2026, 12, 2, 18, 15, tzinfo=UTC).timestamp() * 1000)
        ev = TelemetryEvent(
            home_id="home_sum",
            camera_id="cam_lr",
            room_name="Living Room",
            event_type=TelemetryEventType.HEARTBEAT,
            camera_state=CameraState.ACTIVE,
            active_person_count=1,
            timestamp_ms=ev_ms,
        )
        session.add(
            TelemetryEventRow(
                event_id=ev.event_id,
                org_id="family_default",
                home_id="home_sum",
                camera_id="cam_lr",
                room_name="Living Room",
                event_type=ev.event_type.value,
                camera_state=ev.camera_state.value,
                down_tier="NONE",
                timestamp_ms=ev_ms,
                payload_json=ev.model_dump_json(),
                pipeline_version="vision-0.4.0",
                created_at_ms=ev_ms,
            )
        )
        # Seed an old digest row that was already notified previously
        session.add(
            DailyDigestRow(
                digest_id="dg_old",
                home_id="home_sum",
                local_date="2026-12-02",
                summary_text="Old outdated summary text",
                metrics_json=json.dumps({"narrative": "Old outdated narrative."}),
                delivered_channels_json='["sms"]',
                pipeline_version="summary-0.4.0",
                sent_at_ms=base_ms - 60_000,
                notified_at_ms=base_ms - 60_000,
            )
        )

    app = create_app(
        db=db,
        clock=clock,
        notifier=notifier,
        admin_api_key="test-admin-key",
        internal_api_key="test-internal-key",
        oauth_config=oauth_cfg,
        enable_background_tasks=False,
    )
    owner_tok = _mint_session_jwt(
        secret=secret, user_id="u_owner", email="owner@example.com", now_sec=int(time.time())
    )
    headers = {"Authorization": f"Bearer {owner_tok}"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        create_resp = await client.post(
            "/v1/admin/reprocess/runs",
            json={
                "mode": "resummarize_only",
                "apply_mode": "dry_run",
                "date_start": "2026-12-02",
                "date_end": "2026-12-02",
            },
            headers=headers,
        )
        assert create_resp.status_code == 202
        run = create_resp.json()["run"]
        assert run["status"] == "COMPLETED"
        assert run["items_done"] == 1
        item = run["items"][0]
        assert item["diff"]["digest_changed"] is True
        assert "Old outdated narrative." in item["before_metrics"]["digest_narrative"]
        assert "Living Room" in item["after_metrics"]["digest_narrative"]

        # Dry-run MUST NOT mutate live DailyDigestRow yet
        async with db.session() as session:
            dg = await session.get(DailyDigestRow, "dg_old")
            assert dg is not None
            assert dg.summary_text == "Old outdated summary text"

        # Promote Dry-Run -> live DailyDigestRow updates silently, preserving notified_at_ms
        promote_resp = await client.post(
            f"/v1/admin/reprocess/runs/{run['run_id']}/promote",
            headers=headers,
        )
        assert promote_resp.status_code == 200
        assert promote_resp.json()["run"]["status"] == "PROMOTED"

        async with db.session() as session:
            dg_after = await session.get(DailyDigestRow, "dg_old")
            assert dg_after is not None
            assert "Living Room" in dg_after.summary_text
            assert dg_after.pipeline_version == get_summary_pipeline_version()
            assert dg_after.reprocess_run_id == run["run_id"]
            # CRITICAL: notified_at_ms & delivered_channels_json strictly preserved!
            assert dg_after.notified_at_ms == base_ms - 60_000
            assert dg_after.delivered_channels_json == '["sms"]'

        # Zero SMS, voice, or push notifications dispatched
        assert len(notifier.sent) == 0

    await db.dispose()


@pytest.mark.asyncio
async def test_full_vision_reprocess_dry_run_promote_suppresses_false_alarm_and_protects_audit() -> (
    None
):
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    base_ms = int(datetime(2026, 12, 2, 20, 0, tzinfo=UTC).timestamp() * 1000)
    clip_start_ms = int(datetime(2026, 12, 2, 18, 0, tzinfo=UTC).timestamp() * 1000)
    clock = SimulatedClock(start_ms=base_ms)
    cipher = TokenCipher({"k1": base64.b64decode(generate_encryption_key_b64())}, primary_kid="k1")
    notifier = FakeNotificationDispatcher()
    clip_bytes = _encode_synthetic_mp4_bytes(num_frames=8, fps=4)
    secret = "test-owner-session-secret-32bytes"

    def _mock_ring(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/history/devices/cam_01/events":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "hist_ev_001",
                            "type": "recording_available",
                            "attributes": {
                                "sub_type": "human",
                                "start": clip_start_ms,
                                "end": clip_start_ms + 8_000,
                            },
                        }
                    ]
                },
            )
        if request.url.path == "/v1/devices/cam_01/media/video/download":
            return httpx.Response(200, content=clip_bytes, headers={"Content-Type": "video/mp4"})
        return httpx.Response(404)

    ring_http = httpx.AsyncClient(transport=httpx.MockTransport(_mock_ring))
    ring_client = RingPartnerClient(http_client=ring_http)

    async with db.session() as session, session.begin():
        session.add(
            UserAccountRow(
                user_id="u_owner",
                email="owner@example.com",
                display_name="Owner",
                role="super_admin",
                org_id="family_default",
                enabled=True,
                created_at_ms=base_ms,
                updated_at_ms=base_ms,
            )
        )
        thresh = DetectionThresholds(vlm_enabled=True, vlm_monthly_cap_per_home=25)
        session.add(
            HomeRow(
                home_id="home_vis",
                org_id="family_default",
                display_name="Maple Home",
                timezone="America/Los_Angeles",
                thresholds_json=thresh.model_dump_json(),
                created_at_ms=base_ms - 86_400_000,
                updated_at_ms=base_ms,
            )
        )
        session.add(
            RingAccountRow(
                ring_account_id="ring_acct_1",
                home_id="home_vis",
                org_id="family_default",
                auth_status="ACTIVE",
                access_token_enc=cipher.encrypt("tok_abc", aad="ring_acct_1").ciphertext_b64,
                refresh_token_enc=cipher.encrypt("ref_abc", aad="ring_acct_1").ciphertext_b64,
                token_kid="k1",
                token_version=1,
                expires_at_ms=base_ms + 3_600_000,
                last_refresh_at_ms=base_ms,
                created_at_ms=base_ms,
                updated_at_ms=base_ms,
            )
        )
        session.add(
            CameraRow(
                camera_id="cam_01",
                home_id="home_vis",
                ring_account_id="ring_acct_1",
                org_id="family_default",
                room_name="Kitchen",
                online_status="online",
                recording_access_enabled=True,
                created_at_ms=base_ms - 86_400_000,
                updated_at_ms=base_ms,
            )
        )
        # Old chunk from legacy version
        session.add(
            AnalyzedMediaChunkRow(
                chunk_id="ch_legacy_1",
                home_id="home_vis",
                camera_id="cam_01",
                external_chunk_key="ring_clip:cam_01:hist_ev_001",
                source_kind="ring_clip",
                status="ANALYZED",
                chunk_started_at_ms=clip_start_ms,
                chunk_ended_at_ms=clip_start_ms + 8_000,
                frames_analyzed=2,
                frames_with_person=0,
                persons_detected_max=0,
                detection_summary="Legacy empty summary",
                pipeline_version="vision-0.3.0",
                created_at_ms=clip_start_ms,
                analyzed_at_ms=clip_start_ms + 10_000,
            )
        )
        # Human-acknowledged FALSE_ALARM incident + audit log that MUST be preserved
        session.add(
            IncidentRow(
                incident_id="inc_fa_1",
                org_id="family_default",
                home_id="home_vis",
                camera_id="cam_01",
                room_name="Kitchen",
                cluster_key="home_vis:cam_01:bucket:1",
                down_tier=DownTier.TIER1_OPEN_FLOOR.value,
                status="FALSE_ALARM",
                ack_action="false_alarm",
                acked_by="Family Caregiver",
                acked_channel="web_ack",
                acked_at_ms=clip_start_ms + 30_000,
                retention_expires_at_ms=base_ms + 30 * 86_400_000,
                created_at_ms=clip_start_ms + 5_000,
                updated_at_ms=clip_start_ms + 30_000,
            )
        )
        session.add(
            MediaAuditLogRow(
                audit_id="aud_1",
                incident_id="inc_fa_1",
                home_id="home_vis",
                actor="Family Caregiver",
                action="ack:false_alarm",
                channel="web_ack",
                viewed_at_ms=clip_start_ms + 30_000,
            )
        )

    oauth_cfg = OAuthConfig(
        session_signing_secret=secret,
        owner_admin_emails=("owner@example.com",),
    )
    app = create_app(
        db=db,
        clock=clock,
        notifier=notifier,
        cipher=cipher,
        ring_client=ring_client,
        admin_api_key="test-admin-key",
        internal_api_key="test-internal-key",
        oauth_config=oauth_cfg,
        enable_background_tasks=False,
    )
    owner_tok = _mint_session_jwt(
        secret=secret, user_id="u_owner", email="owner@example.com", now_sec=int(time.time())
    )
    headers = {"Authorization": f"Bearer {owner_tok}"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/admin/reprocess/runs",
            json={
                "mode": "full_vision",
                "apply_mode": "dry_run",
                "date_start": "2026-12-02",
                "date_end": "2026-12-02",
                "respect_vlm_opt_in": True,
            },
            headers=headers,
        )
        assert resp.status_code == 202
        run_id = resp.json()["run"]["run_id"]
        assert resp.json()["run"]["status"] == "QUEUED"

        # Vision worker claims and executes the isolated reprocess_home_day job
        runtime = MultiHomeVisionRuntime(
            db=db,
            engine=_StandingPersonEngine(),
            ring_client=ring_client,
            cipher=cipher,
            auth_config=RingAuthConfig(
                client_id="c",
                client_secret="s",
                redirect_uri="http://localhost:8080/auth/ring/callback",
            ),
            clock=clock,
            worker_id="vision-test-reprocess",
        )
        processed = await runtime.process_one_job()
        assert processed is not None
        assert processed.frames_processed >= 4
        # Live runtime state MUST remain completely untouched!
        assert len(runtime._homes) == 0
        assert len(runtime._last_frame_ts_by_cam) == 0

        # Inspect Dry-Run diff via API
        detail_resp = await client.get(f"/v1/admin/reprocess/runs/{run_id}", headers=headers)
        assert detail_resp.status_code == 200
        run_detail = detail_resp.json()["run"]
        assert run_detail["status"] == "COMPLETED"
        assert run_detail["clips_processed"] == 1
        assert run_detail["frames_analyzed"] >= 4
        item = run_detail["items"][0]
        assert item["vlm_opted_in"] is True
        assert item["diff"]["prior_false_alarms"] == 1
        assert item["diff"]["suppressed_false_alarms"] == 1

        # Before Promote: legacy chunk is still untouched!
        async with db.session() as session:
            legacy_chunk = await session.get(AnalyzedMediaChunkRow, "ch_legacy_1")
            assert legacy_chunk is not None
            assert legacy_chunk.pipeline_version == "vision-0.3.0"
            assert legacy_chunk.detection_summary == "Legacy empty summary"

        # Promote Dry-Run atomically
        prom = await client.post(f"/v1/admin/reprocess/runs/{run_id}/promote", headers=headers)
        assert prom.status_code == 200
        assert prom.json()["run"]["status"] == "PROMOTED"

        # Verify live chunk, telemetry, digest updated & human-audited incident preserved
        async with db.session() as session:
            updated_chunk = await session.get(AnalyzedMediaChunkRow, "ch_legacy_1")
            assert updated_chunk is not None
            assert updated_chunk.pipeline_version == get_vision_pipeline_version()
            assert updated_chunk.reprocess_run_id == run_id
            assert updated_chunk.persons_detected_max >= 1

            tel_rows = list(
                (
                    await session.execute(
                        select(TelemetryEventRow).where(TelemetryEventRow.home_id == "home_vis")
                    )
                ).scalars()
            )
            assert len(tel_rows) >= 1
            assert all(r.reprocess_run_id == run_id for r in tel_rows)

            inc = await session.get(IncidentRow, "inc_fa_1")
            assert inc is not None
            assert inc.status == "FALSE_ALARM"
            assert inc.acked_by == "Family Caregiver"
            details = json.loads(inc.details_json)
            assert details["reprocess_assessments"][-1]["still_triggered"] is False

            aud = await session.get(MediaAuditLogRow, "aud_1")
            assert aud is not None

        assert len(notifier.sent) == 0

        await runtime.aclose()

    await ring_http.aclose()
    await db.dispose()


@pytest.mark.asyncio
async def test_live_safety_job_preempts_backfill_and_cancel_drains_queue() -> None:
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    queue = DurableJobQueue(is_postgres=False)
    now_ms = 1_764_500_000_000

    # 1. Enqueue backfill job FIRST (earlier created_at_ms), then live motion_human job SECOND
    async with db.session() as session, session.begin():
        backfill_id = await queue.enqueue_job(
            session,
            home_id="h1",
            camera_id="reprocess:2026-12-02",
            job_type="reprocess_home_day",
            payload={"run_id": "r1"},
            now_ms=now_ms,
        )
        live_id = await queue.enqueue_job(
            session,
            home_id="h1",
            camera_id="cam_live",
            job_type="motion_human",
            payload={"timestamp": now_ms + 1_000},
            now_ms=now_ms + 1_000,
        )

    # Claiming next job MUST return the higher-priority live motion_human job first!
    async with db.session() as session, session.begin():
        first = await queue.claim_next_job(session, worker_id="w1", now_ms=now_ms + 2_000)
        assert first is not None
        assert first.job_id == live_id
        assert first.priority == JOB_PRIORITY_LIVE

        second = await queue.claim_next_job(session, worker_id="w1", now_ms=now_ms + 2_000)
        assert second is not None
        assert second.job_id == backfill_id
        assert second.priority == JOB_PRIORITY_BACKFILL

    # 2. Cooperative cancellation marks run + items CANCELLED and drains pending vision_jobs
    base_ms = int(datetime(2026, 12, 2, 20, 0, tzinfo=UTC).timestamp() * 1000)
    clock = SimulatedClock(start_ms=base_ms)
    secret = "test-owner-session-secret-32bytes"
    async with db.session() as session, session.begin():
        session.add(
            UserAccountRow(
                user_id="u_owner",
                email="owner@example.com",
                display_name="Owner",
                role="super_admin",
                org_id="family_default",
                enabled=True,
                created_at_ms=base_ms,
                updated_at_ms=base_ms,
            )
        )
        session.add(
            HomeRow(
                home_id="h1",
                org_id="family_default",
                display_name="Home 1",
                timezone="America/Los_Angeles",
                created_at_ms=base_ms,
                updated_at_ms=base_ms,
            )
        )

    app = create_app(
        db=db,
        clock=clock,
        admin_api_key="test-admin-key",
        internal_api_key="test-internal-key",
        oauth_config=OAuthConfig(
            session_signing_secret=secret,
            owner_admin_emails=("owner@example.com",),
        ),
        enable_background_tasks=False,
    )
    owner_tok = _mint_session_jwt(
        secret=secret, user_id="u_owner", email="owner@example.com", now_sec=int(time.time())
    )
    headers = {"Authorization": f"Bearer {owner_tok}"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/v1/admin/reprocess/runs",
            json={
                "mode": "full_vision",
                "apply_mode": "dry_run",
                "date_start": "2026-12-01",
                "date_end": "2026-12-02",
            },
            headers=headers,
        )
        assert created.status_code == 202
        run_id = created.json()["run"]["run_id"]

        cancelled = await client.post(
            f"/v1/admin/reprocess/runs/{run_id}/cancel",
            headers=headers,
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["run"]["status"] == "CANCELLED"
        assert all(it["status"] == "CANCELLED" for it in cancelled.json()["run"]["items"])

        async with db.session() as session:
            pending_reprocess = list(
                (
                    await session.execute(
                        select(VisionJobRow).where(
                            VisionJobRow.job_type == "reprocess_home_day",
                            VisionJobRow.status == "PENDING",
                        )
                    )
                ).scalars()
            )
            assert len(pending_reprocess) == 0

    await db.dispose()


@pytest.mark.asyncio
async def test_create_run_enforces_parent_fk_order_and_snapshot_fallback_on_403() -> None:
    """Enforce SQLite FK constraints (mirroring Postgres) and test 403 -> snapshot fallback."""
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")

    def _enable_sqlite_fk(dbapi_conn: Any, _conn_record: Any) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    event.listen(db.engine.sync_engine, "connect", _enable_sqlite_fk)
    await db.create_schema()

    base_ms = int(datetime(2026, 12, 2, 20, 0, tzinfo=UTC).timestamp() * 1000)
    clip_start_ms = int(datetime(2026, 12, 2, 18, 0, tzinfo=UTC).timestamp() * 1000)
    clock = SimulatedClock(start_ms=base_ms)
    cipher = TokenCipher({"k1": base64.b64decode(generate_encryption_key_b64())}, primary_kid="k1")
    secret = "test-owner-session-secret-32bytes"

    img = np.full((120, 160, 3), 90, dtype=np.uint8)
    ok, enc_buf = cv2.imencode(".jpg", img)
    assert ok
    snap_jpeg = enc_buf.tobytes()

    def _mock_ring_403_clip(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/history/devices/cam_403/events":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "hist_403_001",
                            "type": "recording_available",
                            "attributes": {
                                "sub_type": "human",
                                "start": clip_start_ms,
                                "end": clip_start_ms + 10_000,
                            },
                        }
                    ]
                },
            )
        if request.url.path == "/v1/devices/cam_403/media/video/download":
            return httpx.Response(403, json={"errors": [{"status": "403", "code": "FORBIDDEN"}]})
        if request.url.path == "/v1/devices/cam_403/media/image/download":
            return httpx.Response(200, content=snap_jpeg, headers={"Content-Type": "image/jpeg"})
        return httpx.Response(404)

    ring_http = httpx.AsyncClient(transport=httpx.MockTransport(_mock_ring_403_clip))
    ring_client = RingPartnerClient(http_client=ring_http)

    async with db.session() as session, session.begin():
        session.add(
            UserAccountRow(
                user_id="u_owner",
                email="owner@example.com",
                display_name="Owner",
                role="super_admin",
                org_id="family_default",
                enabled=True,
                created_at_ms=base_ms,
                updated_at_ms=base_ms,
            )
        )
        session.add(
            HomeRow(
                home_id="home_fk",
                org_id="family_default",
                display_name="FK Guarded Home",
                timezone="America/Los_Angeles",
                created_at_ms=base_ms - 86_400_000,
                updated_at_ms=base_ms,
            )
        )
        await session.flush()
        session.add(
            RingAccountRow(
                ring_account_id="ring_fk",
                home_id="home_fk",
                org_id="family_default",
                auth_status="ACTIVE",
                access_token_enc=cipher.encrypt("tok_fk", aad="ring_fk").ciphertext_b64,
                refresh_token_enc=cipher.encrypt("ref_fk", aad="ring_fk").ciphertext_b64,
                token_kid="k1",
                token_version=1,
                expires_at_ms=base_ms + 3_600_000,
                last_refresh_at_ms=base_ms,
                created_at_ms=base_ms,
                updated_at_ms=base_ms,
            )
        )
        await session.flush()
        session.add(
            CameraRow(
                camera_id="cam_403",
                home_id="home_fk",
                ring_account_id="ring_fk",
                org_id="family_default",
                room_name="Hallway",
                online_status="online",
                recording_access_enabled=True,
                created_at_ms=base_ms - 86_400_000,
                updated_at_ms=base_ms,
            )
        )

    app = create_app(
        db=db,
        clock=clock,
        cipher=cipher,
        ring_client=ring_client,
        admin_api_key="test-admin-key",
        internal_api_key="test-internal-key",
        oauth_config=OAuthConfig(
            session_signing_secret=secret,
            owner_admin_emails=("owner@example.com",),
        ),
        enable_background_tasks=False,
    )
    owner_tok = _mint_session_jwt(
        secret=secret, user_id="u_owner", email="owner@example.com", now_sec=int(time.time())
    )
    headers = {"Authorization": f"Bearer {owner_tok}"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/v1/admin/reprocess/runs",
            json={
                "mode": "full_vision",
                "apply_mode": "dry_run",
                "date_start": "2026-12-01",
                "date_end": "2026-12-02",
            },
            headers=headers,
        )
        assert resp.status_code == 202
        run_id = resp.json()["run"]["run_id"]
        assert resp.json()["run"]["items_total"] == 2

        runtime = MultiHomeVisionRuntime(
            db=db,
            engine=_StandingPersonEngine(),
            ring_client=ring_client,
            cipher=cipher,
            auth_config=RingAuthConfig(
                client_id="c",
                client_secret="s",
                redirect_uri="http://localhost:8080/auth/ring/callback",
            ),
            clock=clock,
            worker_id="vision-test-403-fallback",
        )
        # Process both queued home-day jobs
        assert await runtime.process_one_job() is not None
        assert await runtime.process_one_job() is not None

        detail_resp = await client.get(f"/v1/admin/reprocess/runs/{run_id}", headers=headers)
        assert detail_resp.status_code == 200
        detail = detail_resp.json()["run"]
        assert detail["status"] == "COMPLETED"
        # Clip returned 403 -> automatically fell back to historical snapshot (1 frame analyzed!)
        assert detail["clips_processed"] == 1
        assert detail["frames_analyzed"] == 1
        await runtime.aclose()

    await ring_http.aclose()
    await db.dispose()
