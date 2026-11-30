"""FastAPI control-plane, HMAC webhook ingest, OAuth account linking, device sync, and debug UI.

Implements Phase 1 production architecture (ADR-001, ADR-004, ADR-005):
- Dedicated fast webhook ingest: constant-time raw-body HMAC-SHA256 verification (401 on invalid),
  atomic Postgres `ON CONFLICT (request_id) DO NOTHING` dedupe, durable `SKIP LOCKED` job enqueue
  + `pg_notify`, returning HTTP 200 in <50ms.
- Dual-mode Ring OAuth account linking (Partner-initiated PKCE S256 + Ring-initiated seam).
- Device discovery sync with battery-camera and missing-permission onboarding warnings.
- Universal ADR-005 `POST /v1/telemetry` persistence.
- Live pose-overlay debug UI (`/debug/live`, `/debug/cameras`, `/debug/snapshot/{camera_id}`).
"""

from __future__ import annotations

import base64
import hmac
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import structlog
from fastapi import FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from hearthguard_backend.debug_overlay import DEBUG_LIVE_HTML, DebugCameraFrame, DebugFrameHub
from hearthguard_backend.token_refresher import RefreshStatus, RingTokenRefresher
from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.crypto import TokenCipher, generate_encryption_key_b64
from hearthguard_core.db.models import CameraRow, HomeRow, TelemetryEventRow
from hearthguard_core.db.queue import DurableJobQueue
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import TelemetryEvent
from hearthguard_ring_client.auth import (
    PartnerInitiatedPkceStrategy,
    PkcePair,
    RingAuthConfig,
    RingUnauthorizedError,
    generate_pkce_pair,
    verify_ring_webhook_signature,
)
from hearthguard_ring_client.ring_partner import RingPartnerClient

logger = structlog.get_logger(__name__)


@dataclass
class _PendingOAuthState:
    home_id: str
    org_id: str
    pkce: PkcePair
    created_at_ms: int


def _parse_bool_env(name: str, *, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _verify_bearer_token(authorization: str | None, expected_key: str) -> bool:
    """Verify `Authorization: Bearer <token>` in constant time."""
    if not authorization or not expected_key:
        return False
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False
    return hmac.compare_digest(parts[1].strip().encode("utf-8"), expected_key.encode("utf-8"))


def _verify_admin_authorization(authorization: str | None, expected_key: str) -> bool:
    """Verify Bearer token OR HTTP Basic password matching `expected_key` in constant time."""
    if not authorization or not expected_key:
        return False
    if _verify_bearer_token(authorization, expected_key):
        return True
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "basic":
        return False
    try:
        decoded = base64.b64decode(parts[1].strip().encode("ascii"), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return False
    _user, sep, password = decoded.partition(":")
    if not sep:
        return False
    return hmac.compare_digest(password.encode("utf-8"), expected_key.encode("utf-8"))


def _default_cipher() -> TokenCipher:
    if os.environ.get("HEARTHGUARD_TOKEN_ENCRYPTION_KEYS", "").strip():
        return TokenCipher.from_env()
    # Ephemeral key for zero-config local/staging boot when Ring linking isn't enabled yet
    return TokenCipher.from_b64_keyring(
        {"ephemeral": generate_encryption_key_b64()}, primary_kid="ephemeral"
    )


def _default_auth_config() -> RingAuthConfig:
    scopes_raw = os.environ.get("RING_OAUTH_SCOPES", "").strip()
    return RingAuthConfig(
        client_id=os.environ.get("RING_CLIENT_ID", "unconfigured_client_id"),
        client_secret=os.environ.get("RING_CLIENT_SECRET", "unconfigured_client_secret"),
        redirect_uri=os.environ.get(
            "RING_REDIRECT_URI", "http://localhost:8080/auth/ring/callback"
        ),
        scopes=[s for s in scopes_raw.split() if s],
    )


def create_app(
    *,
    webhook_hmac_secret: str | None = None,
    internal_api_key: str | None = None,
    admin_api_key: str | None = None,
    enable_debug_ui: bool | None = None,
    oauth_state_ttl_sec: float = 600.0,
    db: DatabaseManager | None = None,
    cipher: TokenCipher | None = None,
    ring_client: RingPartnerClient | None = None,
    auth_config: RingAuthConfig | None = None,
    clock: Clock | None = None,
    auto_create_schema: bool = True,
) -> FastAPI:
    """Create the HearthGuard Phase 1 FastAPI application."""
    active_clock: Clock = clock or SystemClock()
    hmac_secret = (
        webhook_hmac_secret
        if webhook_hmac_secret is not None
        else os.environ.get("RING_WEBHOOK_HMAC_SECRET", "")
    )
    active_internal_key = (
        internal_api_key
        if internal_api_key is not None
        else os.environ.get("HEARTHGUARD_INTERNAL_API_KEY", "")
    ).strip()
    active_admin_key = (
        admin_api_key
        if admin_api_key is not None
        else os.environ.get("HEARTHGUARD_ADMIN_API_KEY", "")
    ).strip()
    active_debug_ui_enabled = (
        enable_debug_ui
        if enable_debug_ui is not None
        else _parse_bool_env("HEARTHGUARD_ENABLE_DEBUG_UI", default=False)
    )
    oauth_state_ttl_ms = max(1, round(oauth_state_ttl_sec * 1000))
    database_url = os.environ.get("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    owns_db = db is None
    active_db = db or DatabaseManager(database_url, pool_size=3, max_overflow=2, pool_timeout=1.5)
    active_cipher = cipher or _default_cipher()
    owns_ring_client = ring_client is None
    active_ring_client = ring_client or RingPartnerClient()
    active_auth_config = auth_config or _default_auth_config()

    queue = DurableJobQueue(is_postgres=active_db.is_postgres)
    refresher = RingTokenRefresher(
        db=active_db,
        cipher=active_cipher,
        ring_client=active_ring_client,
        auth_config=active_auth_config,
        clock=active_clock,
    )
    debug_hub = DebugFrameHub()
    pending_oauth: dict[str, _PendingOAuthState] = {}
    received_telemetry: list[TelemetryEvent] = []
    schema_ready = False

    def _require_internal_auth(authorization: str | None) -> None:
        if not active_internal_key:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Internal API authentication not configured",
            )
        if not _verify_bearer_token(authorization, active_internal_key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized",
                headers={"WWW-Authenticate": "Bearer"},
            )

    def _require_admin_auth(
        authorization: str | None, *, allow_basic_challenge: bool = False
    ) -> None:
        if not active_admin_key:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Admin API authentication not configured",
            )
        if not _verify_admin_authorization(authorization, active_admin_key):
            challenge = 'Basic realm="HearthGuard Debug"' if allow_basic_challenge else "Bearer"
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized",
                headers={"WWW-Authenticate": challenge},
            )

    def _require_debug_enabled() -> None:
        if not active_debug_ui_enabled:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Not found",
            )

    def _prune_expired_oauth_states(now_ms: int) -> None:
        expired = [
            key
            for key, entry in pending_oauth.items()
            if (now_ms - entry.created_at_ms) > oauth_state_ttl_ms
        ]
        for key in expired:
            pending_oauth.pop(key, None)

    async def _ensure_schema() -> None:
        nonlocal schema_ready
        if auto_create_schema and not schema_ready:
            await active_db.create_schema()
            schema_ready = True

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await _ensure_schema()
        yield
        if owns_ring_client:
            await active_ring_client.aclose()
        if owns_db:
            await active_db.dispose()

    app = FastAPI(title="HearthGuard API", version="0.2.0", lifespan=lifespan)
    app.state.db = active_db
    app.state.queue = queue
    app.state.refresher = refresher
    app.state.debug_hub = debug_hub
    app.state.received_telemetry = received_telemetry
    app.state.pending_oauth = pending_oauth

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "hearthguard-backend"}

    @app.get("/readyz")
    async def readyz() -> dict[str, str]:
        await _ensure_schema()
        return {"status": "ready", "db": "postgres" if active_db.is_postgres else "sqlite"}

    @app.post("/webhooks/ring", status_code=status.HTTP_200_OK)
    async def ring_webhook(
        request: Request,
        x_signature: str | None = Header(default=None, alias="X-Signature"),
    ) -> dict[str, Any]:
        """Ring webhook receiver: raw-bytes HMAC verify + atomic Postgres dedupe + enqueue (<50ms)."""
        await _ensure_schema()
        raw_body = await request.body()
        if not hmac_secret:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Webhook HMAC secret not configured",
            )
        if not verify_ring_webhook_signature(raw_body, x_signature, hmac_secret):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid webhook signature",
            )

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid JSON payload",
            ) from exc

        req_id = str(payload.get("request_id") or "")
        event_type = str(payload.get("type") or "unknown")
        attrs = payload.get("attributes") if isinstance(payload.get("attributes"), dict) else {}
        sub_type = str(attrs.get("sub_type") or "")
        camera_id = str(payload.get("source") or attrs.get("source") or "") or None
        now_ms = active_clock.now_ms()

        # Determine durable job type for motion triggers
        job_type: str | None = None
        if event_type == "motion_detected" and sub_type == "human" and camera_id is not None:
            job_type = "motion_human"

        async with active_db.session() as session, session.begin():
            home_id = "unassigned"
            if camera_id is not None:
                cam = await session.get(CameraRow, camera_id)
                if cam is not None:
                    home_id = cam.home_id
                    if event_type == "device_offline":
                        cam.online_status = "offline"
                        cam.updated_at_ms = now_ms
                    elif event_type == "device_online":
                        cam.online_status = "online"
                        cam.last_seen_at_ms = now_ms
                        cam.updated_at_ms = now_ms

            if req_id:
                accepted, job_id = await queue.dedupe_and_enqueue_webhook(
                    session,
                    request_id=req_id,
                    provider="ring_partner",
                    event_type=event_type,
                    camera_id=camera_id,
                    home_id=home_id,
                    job_type=job_type,
                    payload=payload,
                    now_ms=now_ms,
                )
                if not accepted:
                    return {"status": "duplicate_ignored", "request_id": req_id}
            else:
                job_id = None
                if job_type is not None and camera_id is not None:
                    job_id = await queue.enqueue_job(
                        session,
                        home_id=home_id,
                        camera_id=camera_id,
                        job_type=job_type,
                        payload=payload,
                        now_ms=now_ms,
                    )

        logger.info(
            "ring_webhook_accepted",
            request_id=req_id or None,
            event_type=event_type,
            sub_type=sub_type or None,
            camera_id=camera_id,
            job_id=job_id,
        )
        return {"status": "accepted", "request_id": req_id or None, "job_id": job_id}

    @app.get("/auth/ring/start")
    async def ring_oauth_start(
        home_id: str = Query(..., min_length=1),
        org_id: str = Query(default="family_default"),
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> dict[str, str]:
        """Start Partner-initiated Ring OAuth 2.0 PKCE S256 linking flow (ADR-004)."""
        _require_admin_auth(authorization)
        now_ms = active_clock.now_ms()
        _prune_expired_oauth_states(now_ms)
        pkce = generate_pkce_pair()
        strategy = PartnerInitiatedPkceStrategy()
        authorize_url = strategy.build_authorize_url(active_auth_config, pkce)
        pending_oauth[pkce.state] = _PendingOAuthState(
            home_id=home_id,
            org_id=org_id,
            pkce=pkce,
            created_at_ms=now_ms,
        )
        return {
            "mode": strategy.mode_name,
            "state": pkce.state,
            "authorize_url": authorize_url,
        }

    @app.get("/auth/ring/callback")
    async def ring_oauth_callback(
        code: str = Query(..., min_length=1),
        state: str = Query(..., min_length=1),
    ) -> dict[str, Any]:
        """Complete PKCE S256 callback, store encrypted tokens keyed by Ring Account ID, and sync devices."""
        await _ensure_schema()
        now_ms = active_clock.now_ms()
        _prune_expired_oauth_states(now_ms)
        pending = pending_oauth.pop(state, None)
        if pending is None or (now_ms - pending.created_at_ms) > oauth_state_ttl_ms:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Unknown or expired OAuth state parameter",
            )

        token_resp = await active_ring_client.exchange_authorization_code(
            auth_config=active_auth_config,
            code=code,
            code_verifier=pending.pkce.code_verifier,
        )
        ring_account_id = token_resp.ring_account_id or f"ring_acct_{state[:12]}"
        now_ms = active_clock.now_ms()

        # Ensure parent home row exists
        async with active_db.session() as session, session.begin():
            home = await session.get(HomeRow, pending.home_id)
            if home is None:
                session.add(
                    HomeRow(
                        home_id=pending.home_id,
                        org_id=pending.org_id,
                        display_name=pending.home_id,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                )

        stored = await refresher.store_linked_account(
            ring_account_id=ring_account_id,
            home_id=pending.home_id,
            org_id=pending.org_id,
            token_response=token_resp,
        )
        synced = await _sync_account_devices(ring_account_id)
        return {
            "status": "linked",
            "ring_account_id": stored.ring_account_id,
            "home_id": stored.home_id,
            "token_version": stored.token_version,
            "cameras": synced,
        }

    async def _sync_account_devices(ring_account_id: str) -> list[dict[str, Any]]:
        await _ensure_schema()
        tok = await refresher.read_access_token(ring_account_id)
        try:
            discovered = await active_ring_client.list_devices(tok.access_token)
        except RingUnauthorizedError:
            recovery = await refresher.recover_after_401(
                ring_account_id, failed_token_version=tok.token_version
            )
            if (
                recovery.status not in (RefreshStatus.ROTATED, RefreshStatus.ALREADY_ROTATED)
                or not recovery.access_token
            ):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=f"Ring account requires re-authentication ({recovery.status.value})",
                ) from None
            discovered = await active_ring_client.list_devices(recovery.access_token)

        now_ms = active_clock.now_ms()
        results: list[dict[str, Any]] = []
        async with active_db.session() as session, session.begin():
            for cam in discovered:
                row = await session.get(CameraRow, cam.device_id)
                if row is None:
                    row = CameraRow(
                        camera_id=cam.device_id,
                        home_id=tok.home_id,
                        ring_account_id=ring_account_id,
                        room_name=cam.name,
                        provider="ring_partner",
                        power_source=cam.power_source.value,
                        online_status=cam.online_status,
                        has_active_plan=cam.has_active_plan,
                        motion_events_enabled=cam.motion_events_enabled,
                        recording_access_enabled=cam.recording_access_enabled,
                        component_ids_json=json.dumps(cam.component_ids),
                        warnings_json=json.dumps(cam.onboarding_warnings),
                        last_seen_at_ms=now_ms,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                    session.add(row)
                else:
                    row.room_name = cam.name
                    row.power_source = cam.power_source.value
                    row.online_status = cam.online_status
                    row.has_active_plan = cam.has_active_plan
                    row.motion_events_enabled = cam.motion_events_enabled
                    row.recording_access_enabled = cam.recording_access_enabled
                    row.component_ids_json = json.dumps(cam.component_ids)
                    row.warnings_json = json.dumps(cam.onboarding_warnings)
                    row.last_seen_at_ms = now_ms
                    row.updated_at_ms = now_ms
                results.append(cam.model_dump(mode="json"))
        return results

    @app.post("/v1/ring/accounts/{ring_account_id}/sync-devices")
    async def sync_ring_devices(
        ring_account_id: str,
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> dict[str, Any]:
        _require_admin_auth(authorization)
        cameras = await _sync_account_devices(ring_account_id)
        return {"ring_account_id": ring_account_id, "cameras": cameras}

    @app.get("/v1/homes/{home_id}/cameras")
    async def list_home_cameras(
        home_id: str,
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> dict[str, Any]:
        _require_admin_auth(authorization)
        await _ensure_schema()
        async with active_db.session() as session:
            rows = (
                (await session.execute(select(CameraRow).where(CameraRow.home_id == home_id)))
                .scalars()
                .all()
            )
        return {
            "home_id": home_id,
            "cameras": [
                {
                    "camera_id": r.camera_id,
                    "room_name": r.room_name,
                    "provider": r.provider,
                    "power_source": r.power_source,
                    "online_status": r.online_status,
                    "has_active_plan": r.has_active_plan,
                    "motion_events_enabled": r.motion_events_enabled,
                    "recording_access_enabled": r.recording_access_enabled,
                    "warnings": json.loads(r.warnings_json),
                }
                for r in rows
            ],
        }

    @app.post("/v1/telemetry", status_code=status.HTTP_202_ACCEPTED)
    async def ingest_telemetry(
        event: TelemetryEvent,
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> dict[str, str]:
        """Receive and persist typed ADR-005 TelemetryEvents from cloud or edge VisionPipelines."""
        _require_internal_auth(authorization)
        await _ensure_schema()
        received_telemetry.append(event)
        now_ms = active_clock.now_ms()
        async with active_db.session() as session, session.begin():
            session.add(
                TelemetryEventRow(
                    event_id=event.event_id,
                    org_id=event.org_id,
                    home_id=event.home_id,
                    camera_id=event.camera_id,
                    room_name=event.room_name,
                    event_type=event.event_type.value,
                    camera_state=event.camera_state.value,
                    down_tier=event.down_tier.value,
                    timestamp_ms=event.timestamp_ms,
                    payload_json=event.model_dump_json(),
                    created_at_ms=now_ms,
                )
            )
        logger.info(
            "telemetry_event_ingested",
            event_type=event.event_type.value,
            home_id=event.home_id,
            camera_id=event.camera_id,
            down_tier=event.down_tier.value,
        )
        return {"status": "accepted", "event_id": event.event_id}

    # --- Live Staging Debug Pose Overlay UI (explicit opt-in via HEARTHGUARD_ENABLE_DEBUG_UI) ---

    @app.get("/debug/live", response_class=HTMLResponse)
    async def debug_live_page(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> HTMLResponse:
        _require_debug_enabled()
        _require_admin_auth(authorization, allow_basic_challenge=True)
        return HTMLResponse(content=DEBUG_LIVE_HTML, headers={"Cache-Control": "no-store"})

    @app.get("/debug/cameras")
    async def debug_cameras(
        response: Response,
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> dict[str, Any]:
        _require_debug_enabled()
        _require_admin_auth(authorization, allow_basic_challenge=True)
        response.headers["Cache-Control"] = "no-store"
        return {"cameras": debug_hub.list_cameras()}

    @app.get("/debug/snapshot/{camera_id}")
    async def debug_snapshot(
        camera_id: str,
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> Response:
        _require_debug_enabled()
        _require_admin_auth(authorization, allow_basic_challenge=True)
        frame = debug_hub.get(camera_id)
        if frame is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No frame available")
        return Response(
            content=frame.jpeg_bytes,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/debug/frame/{camera_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def debug_publish_frame(
        camera_id: str,
        request: Request,
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_camera_state: str = Header(default="ACTIVE", alias="X-Camera-State"),
        x_person_count: int = Header(default=0, alias="X-Person-Count"),
        x_inference_ms: float = Header(default=0.0, alias="X-Inference-Ms"),
    ) -> Response:
        _require_debug_enabled()
        _require_internal_auth(authorization)
        jpeg_bytes = await request.body()
        if not jpeg_bytes:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Empty frame")
        debug_hub.publish(
            DebugCameraFrame(
                camera_id=camera_id,
                jpeg_bytes=jpeg_bytes,
                timestamp_ms=active_clock.now_ms(),
                camera_state=x_camera_state,
                person_count=x_person_count,
                inference_ms=x_inference_ms,
            )
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return app
