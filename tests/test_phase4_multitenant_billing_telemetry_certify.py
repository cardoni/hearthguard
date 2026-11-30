"""Phase 4 tests: multi-tenant isolation, SubscriptionGate billing, COGS telemetry, consent & Certify."""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

import httpx
import numpy as np
import pytest
from eval.synthetic_scenarios import _make_pose, _person_det
from numpy.typing import NDArray
from scripts.fetch_models import (
    ApprovedModelSpec,
    benchmark_onnx_if_present,
    inspect_local_onnx_artifacts,
    validate_model_license_hygiene,
)

from hearthguard_backend.app import create_app
from hearthguard_backend.billing import BillingEntitlementService
from hearthguard_backend.certify_preflight import evaluate_certify_preflight
from hearthguard_backend.notifiers import FakeNotificationDispatcher
from hearthguard_core.clock import SimulatedClock
from hearthguard_core.config import CameraConfig, HomeConfig
from hearthguard_core.db.models import CameraRow, HomeRow
from hearthguard_core.db.queue import DurableJobQueue
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import (
    CameraProvider,
    CameraState,
    DownTier,
    FrameMetadata,
    PowerSource,
    TelemetryEvent,
    TelemetryEventType,
)
from hearthguard_ring_client.auth import RingAuthConfig
from hearthguard_ring_client.source import VideoFrame
from hearthguard_vision.inference.base import FrameInferenceResult
from hearthguard_vision.pipeline import VisionPipeline
from hearthguard_vision.worker import VisionQueueWorker


def _sign_ring_webhook(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


class _DummyEngine:
    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        del frame_bgr, timestamp_ms
        bbox, pose = _make_pose(cx=0.50, foot_y=0.80, height=0.44, torso_angle_deg=2.0)
        return FrameInferenceResult(
            persons=[_person_det(bbox, pose)],
            inference_ms=12.5,
            model_name="dummy",
        )


async def test_multitenant_scoped_tokens_roles_revocation_and_idor_guards() -> None:
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()

    now_ms = clock.now_ms()
    async with db.session() as session, session.begin():
        session.add(
            HomeRow(
                home_id="home_alpha",
                org_id="org_care_1",
                display_name="Alpha Residence",
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
        )
        session.add(
            HomeRow(
                home_id="home_beta",
                org_id="org_care_2",
                display_name="Beta Residence",
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
        )

    app = create_app(
        internal_api_key="int_key",
        admin_api_key="adm_key",
        db=db,
        clock=clock,
        notifier=FakeNotificationDispatcher(),
    )
    adm = {"Authorization": "Bearer adm_key"}
    internal = {"Authorization": "Bearer int_key"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        # Mint family_admin and family_viewer tokens scoped to home_alpha, plus org_admin for org_care_1
        r_admin_tok = await api.post(
            "/v1/homes/home_alpha/tokens",
            json={"role": "family_admin", "label": "Alpha Admin"},
            headers=adm,
        )
        assert r_admin_tok.status_code == 201
        alpha_admin_hdr = {"Authorization": f"Bearer {r_admin_tok.json()['token']}"}
        alpha_admin_tid = r_admin_tok.json()["token_id"]

        r_viewer_tok = await api.post(
            "/v1/homes/home_alpha/tokens",
            json={"role": "family_viewer", "label": "Alpha Viewer"},
            headers=adm,
        )
        assert r_viewer_tok.status_code == 201
        alpha_viewer_hdr = {"Authorization": f"Bearer {r_viewer_tok.json()['token']}"}

        r_org_tok = await api.post(
            "/v1/admin/org-tokens",
            json={"org_id": "org_care_1", "label": "Org 1 Admin"},
            headers=adm,
        )
        assert r_org_tok.status_code == 201
        org1_hdr = {"Authorization": f"Bearer {r_org_tok.json()['token']}"}

        # family_admin can read & write home_alpha, NEVER home_beta
        assert (
            await api.get("/v1/homes/home_alpha/state", headers=alpha_admin_hdr)
        ).status_code == 200
        assert (
            await api.post(
                "/v1/homes/home_alpha/away", json={"until_ms": None}, headers=alpha_admin_hdr
            )
        ).status_code == 200
        assert (
            await api.get("/v1/homes/home_beta/state", headers=alpha_admin_hdr)
        ).status_code == 403
        assert (
            await api.post(
                "/v1/homes/home_beta/away", json={"until_ms": None}, headers=alpha_admin_hdr
            )
        ).status_code == 403

        # family_viewer can read home_alpha, blocked on writes (403) and home_beta (403)
        assert (
            await api.get("/v1/homes/home_alpha/cameras", headers=alpha_viewer_hdr)
        ).status_code == 200
        assert (
            await api.post(
                "/v1/homes/home_alpha/away", json={"until_ms": None}, headers=alpha_viewer_hdr
            )
        ).status_code == 403
        assert (
            await api.post(
                "/v1/homes/home_alpha/consent",
                json={"consent_type": "resident_monitoring", "accepted_by": "Viewer"},
                headers=alpha_viewer_hdr,
            )
        ).status_code == 403
        assert (
            await api.get("/v1/homes/home_beta/cameras", headers=alpha_viewer_hdr)
        ).status_code == 403

        # org_admin for org_care_1 can access home_alpha (org_care_1), blocked on home_beta (org_care_2)
        assert (await api.get("/v1/homes/home_alpha/state", headers=org1_hdr)).status_code == 200
        assert (await api.get("/v1/homes/home_beta/state", headers=org1_hdr)).status_code == 403

        # Cross-home IDOR prevention on contact, schedule, and incident audit log
        r_beta_contact = await api.post(
            "/v1/homes/home_beta/contacts",
            json={"contact_id": "contact_beta_1", "display_name": "Beta Contact"},
            headers=adm,
        )
        assert r_beta_contact.status_code == 201
        r_idor_contact = await api.post(
            "/v1/homes/home_alpha/contacts",
            json={"contact_id": "contact_beta_1", "display_name": "Hijack"},
            headers=alpha_admin_hdr,
        )
        assert r_idor_contact.status_code == 404

        r_beta_sched = await api.post(
            "/v1/homes/home_beta/schedules",
            json={
                "schedule_id": "sched_beta_1",
                "label": "Beta Caregiver",
                "start_local_hhmm": "09:00",
                "end_local_hhmm": "11:00",
            },
            headers=adm,
        )
        assert r_beta_sched.status_code == 201
        r_idor_sched = await api.post(
            "/v1/homes/home_alpha/schedules",
            json={
                "schedule_id": "sched_beta_1",
                "label": "Hijack",
                "start_local_hhmm": "09:00",
                "end_local_hhmm": "11:00",
            },
            headers=alpha_admin_hdr,
        )
        assert r_idor_sched.status_code == 404

        # Create an incident in home_beta and verify home_alpha cannot read its audit log
        ev_beta = TelemetryEvent(
            home_id="home_beta",
            org_id="org_care_2",
            camera_id="cam_beta",
            room_name="Living Room",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.INCIDENT_TRIGGERED,
            camera_state=CameraState.ACTIVE,
            down_tier=DownTier.FALL_EVENT,
        )
        r_tel = await api.post(
            "/v1/telemetry", json=ev_beta.model_dump(mode="json"), headers=internal
        )
        assert r_tel.status_code == 202
        beta_inc_id = r_tel.json()["incident_id"]
        assert (
            await api.get(
                f"/v1/homes/home_alpha/incidents/{beta_inc_id}/audit-log", headers=alpha_admin_hdr
            )
        ).status_code == 404
        assert (
            await api.get(f"/v1/homes/home_beta/incidents/{beta_inc_id}/audit-log", headers=adm)
        ).status_code == 200

        # Token revocation immediately rejects further calls with 401
        r_rev = await api.delete(f"/v1/homes/home_alpha/tokens/{alpha_admin_tid}", headers=adm)
        assert r_rev.status_code == 200
        assert (
            await api.get("/v1/homes/home_alpha/state", headers=alpha_admin_hdr)
        ).status_code == 401

    await db.dispose()


async def test_subscription_gate_billing_and_active_ack_safety_invariant() -> None:
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()

    now_ms = clock.now_ms()
    async with db.session() as session, session.begin():
        session.add(
            HomeRow(
                home_id="home_bill",
                display_name="Billing Test Home",
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
        )
        session.add(
            CameraRow(
                camera_id="cam_bill_1",
                home_id="home_bill",
                room_name="Living Room",
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
        )

    billing = BillingEntitlementService(db=db, clock=clock)
    # 1. PAST_DUE preserves 7-day safety grace, then blocks after expiry
    await billing.upsert_entitlement(
        home_id="home_bill",
        billing_provider="standalone_stripe",
        plan_tier="family_home",
        entitlement_status="PAST_DUE",
        max_cameras=4,
        current_period_end_ms=now_ms,
    )
    assert (await billing.check_home_entitlement("home_bill", requested_cameras=2)).allowed is True
    assert (await billing.check_home_entitlement("home_bill", requested_cameras=5)).allowed is False

    clock.advance(8 * 86_400)
    expired_dec = await billing.check_home_entitlement("home_bill", requested_cameras=2)
    assert expired_dec.allowed is False
    assert expired_dec.reason == "past_due_grace_expired"

    # 2. Ring Appstore gate allows ACTIVE and blocks SUSPENDED
    await billing.upsert_entitlement(
        home_id="home_bill",
        billing_provider="ring_appstore",
        plan_tier="family_home",
        entitlement_status="ACTIVE",
        max_cameras=8,
    )
    assert (await billing.check_home_entitlement("home_bill")).allowed is True
    await billing.upsert_entitlement(
        home_id="home_bill",
        billing_provider="ring_appstore",
        plan_tier="family_home",
        entitlement_status="CANCELED",
        max_cameras=8,
    )
    assert (await billing.check_home_entitlement("home_bill")).allowed is False

    # 3. Webhook skips vision job enqueue when CANCELED, while active incident ack STILL SUCCEEDS
    webhook_secret = "wh_sec_phase4"
    notifier = FakeNotificationDispatcher()
    app = create_app(
        webhook_hmac_secret=webhook_secret,
        internal_api_key="int_k",
        admin_api_key="adm_k",
        db=db,
        clock=clock,
        notifier=notifier,
    )
    adm = {"Authorization": "Bearer adm_k"}
    internal = {"Authorization": "Bearer int_k"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        await api.post(
            "/v1/homes/home_bill/contacts",
            json={"display_name": "Primary Family", "phone_e164": "+15550001111"},
            headers=adm,
        )
        # Active incident ack must NEVER be blocked by canceled subscription
        ev = TelemetryEvent(
            home_id="home_bill",
            camera_id="cam_bill_1",
            room_name="Living Room",
            timestamp_ms=clock.now_ms(),
            event_type=TelemetryEventType.INCIDENT_TRIGGERED,
            camera_state=CameraState.ACTIVE,
            down_tier=DownTier.FALL_EVENT,
        )
        r_inc = await api.post("/v1/telemetry", json=ev.model_dump(mode="json"), headers=internal)
        assert r_inc.status_code == 202
        inc_id = r_inc.json()["incident_id"]
        token = app.state.ack_signer.sign(
            incident_id=inc_id,
            contact_id="c1",
            contact_name="Primary Family",
            now_ms=clock.now_ms(),
        )
        assert (await api.get(f"/ack/{token}")).status_code == 200
        r_ack = await api.post(f"/ack/{token}", json={"action": "i_have_got_it"})
        assert r_ack.status_code == 200
        assert r_ack.json()["status"] == "ACKED"

        # Motion webhook on canceled home is accepted (200) without enqueuing compute job
        wh_body = json.dumps(
            {
                "request_id": "req_canceled_1",
                "type": "motion_detected",
                "source": "cam_bill_1",
                "attributes": {"sub_type": "human"},
            }
        ).encode("utf-8")
        r_wh = await api.post(
            "/webhooks/ring",
            content=wh_body,
            headers={"X-Signature": _sign_ring_webhook(wh_body, webhook_secret)},
        )
        assert r_wh.status_code == 200
        assert r_wh.json()["entitlement_blocked"] is True
        assert r_wh.json()["job_id"] is None

    await db.dispose()


async def test_cost_telemetry_worker_metering_and_fleet_summary() -> None:
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()

    internal_key = "int_usage_key"
    admin_key = "adm_usage_key"
    app = create_app(
        internal_api_key=internal_key,
        admin_api_key=admin_key,
        db=db,
        clock=clock,
    )
    internal_hdr = {"Authorization": f"Bearer {internal_key}"}
    adm_hdr = {"Authorization": f"Bearer {admin_key}"}

    queue = DurableJobQueue(is_postgres=False)
    async with db.session() as session, session.begin():
        await queue.enqueue_job(
            session,
            home_id="home_meter",
            camera_id="cam_living",
            job_type="motion_human",
            payload={"timestamp": clock.now_ms()},
            now_ms=clock.now_ms(),
        )

    home_cfg = HomeConfig(
        home_id="home_meter",
        org_id="org_fleet",
        display_name="Metered Home",
        cameras=[
            CameraConfig(
                camera_id="cam_living",
                home_id="home_meter",
                org_id="org_fleet",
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
                image_bgr=np.full((120, 160, 3), 80, dtype=np.uint8),
                metadata=FrameMetadata(
                    camera_id="cam_living",
                    home_id="home_meter",
                    timestamp_ms=clock.now_ms() + idx * 200,
                    width=160,
                    height=120,
                    frame_index=idx,
                    provider=CameraProvider.RING_PARTNER,
                    has_audio=False,
                ),
            )
            for idx in range(4)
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
            http_client=api,
            clock=clock,
        )
        summary = await worker.process_one_job()
        assert summary is not None
        assert summary.frames_processed == 4

        # Add egress & messaging telemetry for the same home
        r_add = await api.post(
            "/v1/internal/usage",
            json={
                "home_id": "home_meter",
                "org_id": "org_fleet",
                "rtsps_egress_mb": 512.0,
                "sms_segments": 10,
                "voice_minutes": 2.0,
            },
            headers=internal_hdr,
        )
        assert r_add.status_code == 202
        data = r_add.json()
        assert data["inference_frames"] == 4
        assert data["inference_cpu_ms"] == 50
        assert data["sms_segments"] == 10
        assert data["within_budget"] is True
        assert data["total_estimated_usd"] < 2.50

        # Home report & org-filtered fleet summary match
        r_home = await api.get("/v1/homes/home_meter/cost-telemetry", headers=adm_hdr)
        assert r_home.status_code == 200
        assert r_home.json()["inference_frames"] == 4

        r_fleet = await api.get(
            "/v1/admin/cost-summary", params={"org_id": "org_fleet"}, headers=adm_hdr
        )
        assert r_fleet.status_code == 200
        assert r_fleet.json()["home_count"] == 1
        assert r_fleet.json()["over_budget_homes"] == []

    await db.dispose()


async def test_consent_ledger_certify_preflight_and_model_hygiene(tmp_path: Path) -> None:
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()

    app = create_app(
        webhook_hmac_secret="wh_sec",
        internal_api_key="int_k",
        admin_api_key="adm_k",
        db=db,
        clock=clock,
    )
    adm = {"Authorization": "Bearer adm_k"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        r_c1 = await api.post(
            "/v1/homes/home_legal/consent",
            json={
                "consent_type": "resident_monitoring",
                "policy_version": "2026-11-v1",
                "accepted_by": "Resident",
            },
            headers=adm,
        )
        assert r_c1.status_code == 201
        r_list = await api.get("/v1/homes/home_legal/consents", headers=adm)
        assert r_list.status_code == 200
        assert len(r_list.json()["consents"]) == 1

        # Preflight reports blockers on SQLite & unconfigured Ring creds
        r_pre = await api.get("/v1/admin/certify-preflight", headers=adm)
        assert r_pre.status_code == 200
        assert r_pre.json()["overall_ready"] is False
        assert r_pre.json()["blocker_count"] >= 2

    # Direct preflight unit verification: audio scopes MUST fail blocker check
    bad_audio = evaluate_certify_preflight(
        is_postgres=True,
        has_internal_api_key=True,
        has_admin_api_key=True,
        has_webhook_hmac_secret=True,
        debug_ui_enabled=False,
        auth_config=RingAuthConfig(
            client_id="real_client",
            client_secret="real_secret",
            redirect_uri="https://example.com/auth/ring/callback",
            scopes=["devices.read", "two_way_audio.write"],
        ),
        has_deadman_url=True,
        has_persistent_token_keyring=True,
    )
    assert bad_audio.overall_ready is False
    audio_check = next(c for c in bad_audio.checks if c.check_id == "video_only_zero_audio_scopes")
    assert audio_check.passed is False

    all_green = evaluate_certify_preflight(
        is_postgres=True,
        has_internal_api_key=True,
        has_admin_api_key=True,
        has_webhook_hmac_secret=True,
        debug_ui_enabled=False,
        auth_config=RingAuthConfig(
            client_id="real_client",
            client_secret="real_secret",
            redirect_uri="https://example.com/auth/ring/callback",
            scopes=["devices.read", "video.read"],
        ),
        has_deadman_url=True,
        has_persistent_token_keyring=True,
    )
    assert all_green.overall_ready is True
    assert all_green.blocker_count == 0
    assert all_green.warning_count == 0

    # Model hygiene & ONNX inspection/benchmark CLI helpers
    with pytest.raises(ValueError, match="Disallowed"):
        validate_model_license_hygiene(
            ApprovedModelSpec(
                name="bad-pose",
                onnx_filename="rtmpose_aic_coco.onnx",
                source_checkpoint_url="https://example.com/aic.pth",
                license_code="Apache-2.0",
                dataset="mixed",
                input_wh=(192, 256),
            )
        )
    status_report = inspect_local_onnx_artifacts(tmp_path)
    assert status_report["all_onnx_present"] is False
    bench_report = benchmark_onnx_if_present(tmp_path)
    assert bench_report["benchmarked"] is False

    # Fly Managed Postgres + PgBouncer asyncpg URL translation check
    from hearthguard_core.db.session import prepare_async_database_config

    clean_url, connect_args = prepare_async_database_config(
        "postgres://u:p@pg.internal:5432/hearthguard?sslmode=require&channel_binding=require"
    )
    assert clean_url == "postgresql+asyncpg://u:p@pg.internal:5432/hearthguard"
    assert connect_args["ssl"] == "require"
    assert connect_args["statement_cache_size"] == 0

    await db.dispose()
