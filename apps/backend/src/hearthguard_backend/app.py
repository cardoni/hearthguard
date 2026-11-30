"""FastAPI control-plane, HMAC webhooks, OAuth, incident escalation, POST-only ack, and Twilio webhooks.

Implements Phases 1 & 2 (ADR-001, ADR-004, ADR-005):
- Fail-closed constant-time auth via FastAPI `Depends` (rejects unauthenticated requests before
  Pydantic body parsing).
- Dedicated fast Ring HMAC webhook ingest + atomic Postgres dedupe + durable `SKIP LOCKED` queue.
- Dual-mode Ring OAuth PKCE S256 account linking + device discovery onboarding warnings.
- ADR-005 `POST /v1/telemetry` persistence + automatic idempotent fall incident escalation.
- POST-only signed ack links (`GET /ack/{token}` read-only + audit log; `POST /ack/{token}` mutates).
- Twilio Programmable Voice TTS/DTMF & delivery-receipt webhooks (`X-Twilio-Signature` HMAC-SHA1).
- Independent external dead-man watchdog heartbeat endpoints.
- Opt-in live pose-overlay debug UI (`HEARTHGUARD_ENABLE_DEBUG_UI=false` default).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs
from uuid import uuid4

import structlog
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, text

from hearthguard_backend.ack_tokens import AckTokenError, AckTokenSigner
from hearthguard_backend.billing import (
    BillingEntitlementService,
    BillingProvider,
    EntitlementStatus,
    PlanTier,
)
from hearthguard_backend.certify_preflight import evaluate_certify_preflight
from hearthguard_backend.cost_telemetry import CostTelemetryService
from hearthguard_backend.deadman import DeadManWatchdog
from hearthguard_backend.debug_overlay import DEBUG_LIVE_HTML, DebugCameraFrame, DebugFrameHub
from hearthguard_backend.digest import DailyDigestService
from hearthguard_backend.incidents import AckAction, IncidentEscalationService
from hearthguard_backend.notifiers import (
    NotificationDispatcher,
    TwilioRestDispatcher,
    render_dtmf_response_twiml,
    render_escalation_twiml,
    verify_twilio_signature,
)
from hearthguard_backend.scheduler_rules import RoutineRuleEngine
from hearthguard_backend.tenant_auth import TenantPrincipal, TenantRole, TenantTokenService
from hearthguard_backend.token_refresher import RefreshStatus, RingTokenRefresher
from hearthguard_backend.visits import CaregiverVisitService
from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.crypto import TokenCipher, generate_encryption_key_b64
from hearthguard_core.db.models import (
    ActivityAlertRow,
    CameraRow,
    CaregiverScheduleRow,
    CaregiverVisitRow,
    ConsentRecordRow,
    ContactRow,
    DailyDigestRow,
    HomeRow,
    HomeStateRow,
    IncidentRow,
    MediaAuditLogRow,
    RingAccountRow,
    TelemetryEventRow,
)
from hearthguard_core.db.queue import DurableJobQueue
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import TelemetryEvent, ZonePolygon
from hearthguard_ring_client.auth import (
    PartnerInitiatedPkceStrategy,
    PkcePair,
    RingAuthConfig,
    RingAuthError,
    RingInitiatedLinkingStrategy,
    RingUnauthorizedError,
    generate_pkce_pair,
    verify_ring_webhook_signature,
)
from hearthguard_ring_client.ring_partner import RingPartnerClient, parse_ring_webhook_payload

logger = structlog.get_logger(__name__)


class ContactCreateRequest(BaseModel):
    contact_id: str | None = None
    display_name: str = Field(min_length=1, max_length=128)
    phone_e164: str | None = None
    email: str | None = None
    push_subscription_json: str | None = None
    priority_order: int = Field(default=1, ge=1, le=20)
    channels: list[str] = Field(default_factory=lambda: ["push", "sms", "voice"])
    quiet_hours_start_local: str | None = None
    quiet_hours_end_local: str | None = None
    enabled: bool = True


class AckSubmitRequest(BaseModel):
    action: AckAction


class DeadManBeatRequest(BaseModel):
    service_name: str = Field(min_length=1, max_length=64)
    details: dict[str, Any] = Field(default_factory=dict)


class CameraZonesUpdateRequest(BaseModel):
    zones: list[ZonePolygon]


class ManualAwayRequest(BaseModel):
    until_ms: int | None = None


class CaregiverScheduleCreateRequest(BaseModel):
    schedule_id: str | None = None
    label: str = Field(min_length=1, max_length=128)
    days_of_week: list[int] = Field(default_factory=lambda: [0, 2, 4])
    start_local_hhmm: str = Field(pattern=r"^\d{2}:\d{2}$")
    end_local_hhmm: str = Field(pattern=r"^\d{2}:\d{2}$")
    late_grace_minutes: int = Field(default=20, ge=5, le=120)
    min_duration_minutes: int = Field(default=60, ge=10, le=720)
    alert_on_late_or_missed: bool = True
    enabled: bool = True


class TenantTokenCreateRequest(BaseModel):
    role: TenantRole = "family_admin"
    label: str = Field(default="Family Token", min_length=1, max_length=128)
    ttl_days: int | None = Field(default=90, ge=1, le=365)


class OrgTokenCreateRequest(BaseModel):
    org_id: str = Field(min_length=1, max_length=64)
    label: str = Field(default="Organization Admin Token", min_length=1, max_length=128)
    ttl_days: int | None = Field(default=90, ge=1, le=365)


class EntitlementUpdateRequest(BaseModel):
    org_id: str = "family_default"
    billing_provider: BillingProvider = "standalone_stripe"
    plan_tier: PlanTier = "family_home"
    entitlement_status: EntitlementStatus = "ACTIVE"
    external_subscription_id: str | None = None
    max_cameras: int = Field(default=8, ge=1, le=64)
    monthly_price_cents: int = Field(default=1499, ge=0, le=100_000)
    trial_ends_at_ms: int | None = None
    current_period_end_ms: int | None = None


class UsageRecordRequest(BaseModel):
    home_id: str = Field(min_length=1, max_length=64)
    org_id: str = "family_default"
    inference_frames: int = Field(default=0, ge=0)
    inference_cpu_ms: int = Field(default=0, ge=0)
    rtsps_egress_mb: float = Field(default=0.0, ge=0.0)
    snapshot_fetches: int = Field(default=0, ge=0)
    sms_segments: int = Field(default=0, ge=0)
    voice_minutes: float = Field(default=0.0, ge=0.0)
    vlm_calls: int = Field(default=0, ge=0)
    billing_month: str | None = None


class ConsentRecordRequest(BaseModel):
    consent_type: str = Field(
        pattern=r"^(resident_monitoring|caregiver_notice|privacy_policy|terms_of_service)$"
    )
    policy_version: str = Field(default="2026-11-v1", min_length=1, max_length=32)
    accepted_by: str = Field(min_length=1, max_length=128)
    notes: str | None = Field(default=None, max_length=500)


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


def _render_ring_link_html(
    *,
    home_id: str,
    camera_names: list[str],
    home_url: str,
    nonce: str = "",
    time_str: str = "",
    completed: bool = False,
) -> str:
    safe_home = html.escape(home_id)
    if camera_names:
        items = "".join(f"<li>{html.escape(name)}</li>" for name in camera_names)
        cam_html = f'<ul id="cam-list">{items}</ul>'
    else:
        cam_html = (
            '<div id="cam-list"><p>Activating Ring camera permissions...</p></div>'
            if not completed and nonce and time_str
            else '<div id="cam-list"><p>No cameras synced yet. They will appear automatically '
            "once shared in Ring.</p></div>"
        )
    link_block = ""
    if home_url.startswith(("https://", "http://")):
        safe_url = html.escape(home_url, quote=True)
        link_block = f'<p><a href="{safe_url}">Open HearthGuard Home</a></p>'

    action_block = ""
    script_block = ""
    if not completed and nonce and time_str:
        safe_nonce = html.escape(nonce, quote=True)
        safe_time = html.escape(time_str, quote=True)
        action_block = (
            '<p id="link-status">Activating your Ring integration and syncing shared cameras...</p>'
            '<form id="link-complete-form" method="post" action="/auth/ring/link/complete">'
            f'<input type="hidden" name="nonce" value="{safe_nonce}">'
            f'<input type="hidden" name="time" value="{safe_time}">'
            '<button id="complete-btn" type="submit" '
            'style="padding:.65rem 1.1rem;border-radius:8px;border:none;background:#111;'
            'color:#fff;font-size:1rem;cursor:pointer">Finish Connecting to Ring</button>'
            "</form>"
        )
        script_block = (
            "<script>"
            "(function(){"
            "var form=document.getElementById('link-complete-form');"
            "var statusEl=document.getElementById('link-status');"
            "var headingEl=document.getElementById('link-heading');"
            "var countEl=document.getElementById('cam-heading');"
            "var listEl=document.getElementById('cam-list');"
            "var btn=document.getElementById('complete-btn');"
            "if(!form||!window.fetch){return;}"
            "var body=new URLSearchParams({"
            "nonce:form.elements.namedItem('nonce').value,"
            "time:form.elements.namedItem('time').value"
            "});"
            "btn.disabled=true;"
            "fetch('/auth/ring/link/complete',{"
            "method:'POST',"
            "headers:{'Accept':'application/json','Content-Type':'application/x-www-form-urlencoded'},"
            "body:body.toString()"
            "}).then(function(r){"
            "return r.json().then(function(d){return {ok:r.ok,data:d};});"
            "}).then(function(res){"
            "if(!res.ok){"
            "statusEl.textContent='Could not complete activation automatically ('+"
            "(res.data&&res.data.detail?res.data.detail:'error')+'). Tap below to retry.';"
            "btn.disabled=false;return;}"
            "var cams=(res.data&&res.data.cameras)||[];"
            "headingEl.textContent='Ring Account Active';"
            "statusEl.textContent='Integration completed! You can return to the Ring app now.';"
            "form.style.display='none';"
            "countEl.textContent='Connected Cameras ('+cams.length+')';"
            "if(cams.length>0){"
            "var ul=document.createElement('ul');"
            "cams.forEach(function(c){"
            "var li=document.createElement('li');"
            "li.textContent=c.room_name||c.name||c.camera_id||c.device_id||'Ring Camera';"
            "ul.appendChild(li);});"
            "listEl.replaceChildren(ul);"
            "}else{"
            "var p=document.createElement('p');"
            "p.textContent='Integration is active. Share cameras in the Ring app to start monitoring.';"
            "listEl.replaceChildren(p);}"
            "}).catch(function(){"
            "statusEl.textContent='Tap Finish Connecting to Ring to complete activation.';"
            "btn.disabled=false;});"
            "})();"
            "</script>"
        )

    heading = "Ring Account Active" if completed else "Ring Account Linked"
    return (
        "<!DOCTYPE html>"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>HearthGuard — Ring Connected</title>"
        "<style>body{font-family:system-ui,-apple-system,sans-serif;max-width:560px;"
        "margin:2rem auto;padding:0 1rem;color:#111;line-height:1.5}"
        ".card{border:1px solid #d4d4d8;border-radius:12px;padding:1.25rem;background:#fafafa}"
        ".note{font-size:.875rem;color:#52525b;margin-top:1rem}</style></head>"
        "<body><div class='card'>"
        f"<h1 id='link-heading'>{heading}</h1>"
        f"<p>Your Ring cameras are connected to HearthGuard (<strong>{safe_home}</strong>).</p>"
        f"{action_block}"
        f"<h2 id='cam-heading'>Connected Cameras ({len(camera_names)})</h2>{cam_html}"
        f"{link_block}"
        "<p class='note'>HearthGuard is strictly video-only (zero audio capture, zero facial "
        "recognition) and is a general-wellness monitoring tool—it does not diagnose medical "
        "conditions and never automatically calls 911.</p>"
        f"</div>{script_block}</body></html>"
    )


def _render_ring_home_html(*, web_base: str) -> str:
    dashboard_block = ""
    is_local_env = os.environ.get("HEARTHGUARD_ENV", "local").strip().lower() in {
        "",
        "local",
        "dev",
        "development",
        "test",
    }
    is_localhost_url = web_base.startswith(("http://localhost", "http://127.0.0.1"))
    if web_base.startswith(("https://", "http://")) and (is_local_env or not is_localhost_url):
        safe_url = html.escape(web_base, quote=True)
        dashboard_block = f'<p><a href="{safe_url}">Open HearthGuard Dashboard</a></p>'
    return (
        "<!DOCTYPE html>"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>HearthGuard — Ring Integration</title>"
        "<style>body{font-family:system-ui,-apple-system,sans-serif;max-width:560px;"
        "margin:2rem auto;padding:0 1rem;color:#111;line-height:1.5}"
        ".card{border:1px solid #d4d4d8;border-radius:12px;padding:1.25rem;background:#fafafa}"
        ".note{font-size:.875rem;color:#52525b;margin-top:1rem}</style></head>"
        "<body><div class='card'>"
        "<h1>HearthGuard</h1>"
        "<p>Video-only senior-safety monitoring for Ring cameras.</p>"
        "<ul>"
        "<li>Strictly video-only (zero audio decode or recording)</li>"
        "<li>No facial recognition or biometrics; faces blurred on incident frames</li>"
        "<li>Manage camera permissions or disconnect anytime in the Ring app</li>"
        "</ul>"
        f"{dashboard_block}"
        "<p class='note'>General-wellness monitoring tool only. HearthGuard never automatically "
        "calls 911—always contact emergency services directly in an emergency.</p>"
        "</div></body></html>"
    )


def _has_real_ring_oauth_creds(auth_config: RingAuthConfig) -> bool:
    return (
        bool(auth_config.client_id.strip())
        and auth_config.client_id != "unconfigured_client_id"
        and bool(auth_config.client_secret.strip())
        and auth_config.client_secret != "unconfigured_client_secret"
    )


def _default_cipher() -> TokenCipher:
    if os.environ.get("HEARTHGUARD_TOKEN_ENCRYPTION_KEYS", "").strip():
        return TokenCipher.from_env()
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
    ack_signing_secret: str | None = None,
    twilio_auth_token: str | None = None,
    enable_debug_ui: bool | None = None,
    oauth_state_ttl_sec: float = 600.0,
    public_web_base_url: str | None = None,
    public_api_base_url: str | None = None,
    deadman_watchdog_url: str | None = None,
    db: DatabaseManager | None = None,
    cipher: TokenCipher | None = None,
    ring_client: RingPartnerClient | None = None,
    auth_config: RingAuthConfig | None = None,
    notifier: NotificationDispatcher | None = None,
    watchdog: DeadManWatchdog | None = None,
    clock: Clock | None = None,
    auto_create_schema: bool = True,
) -> FastAPI:
    """Create the HearthGuard FastAPI application (Phases 1 & 2)."""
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
    active_ack_secret = (
        (
            ack_signing_secret
            if ack_signing_secret is not None
            else os.environ.get("HEARTHGUARD_ACK_SIGNING_SECRET", "")
        ).strip()
        or active_internal_key
        or "ephemeral_dev_ack_secret_change_in_prod"
    )
    active_twilio_token = (
        twilio_auth_token
        if twilio_auth_token is not None
        else os.environ.get("TWILIO_AUTH_TOKEN", "")
    ).strip()
    active_debug_ui_enabled = (
        enable_debug_ui
        if enable_debug_ui is not None
        else _parse_bool_env("HEARTHGUARD_ENABLE_DEBUG_UI", default=False)
    )
    web_base = (
        public_web_base_url
        if public_web_base_url is not None
        else os.environ.get("HEARTHGUARD_PUBLIC_WEB_URL", "http://localhost:3000")
    )
    api_base = (
        public_api_base_url
        if public_api_base_url is not None
        else os.environ.get("HEARTHGUARD_PUBLIC_API_URL", "http://localhost:8080")
    )
    oauth_state_ttl_ms = max(1, round(oauth_state_ttl_sec * 1000))
    database_url = os.environ.get("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    owns_db = db is None
    active_db = db or DatabaseManager(database_url, pool_size=3, max_overflow=2, pool_timeout=1.5)
    active_cipher = cipher or _default_cipher()
    owns_ring_client = ring_client is None
    active_ring_client = ring_client or RingPartnerClient()
    active_auth_config = auth_config or _default_auth_config()

    owns_notifier = notifier is None
    active_notifier: NotificationDispatcher = notifier or TwilioRestDispatcher(
        account_sid=os.environ.get("TWILIO_ACCOUNT_SID", ""),
        auth_token=active_twilio_token,
        from_phone_e164=os.environ.get("TWILIO_FROM_NUMBER", ""),
        push_webhook_url=os.environ.get("PUSH_WEBHOOK_URL") or None,
    )
    ack_signer = AckTokenSigner(active_ack_secret)
    incident_service = IncidentEscalationService(
        db=active_db,
        dispatcher=active_notifier,
        ack_signer=ack_signer,
        public_web_base_url=web_base,
        public_api_base_url=api_base,
        clock=active_clock,
    )
    visit_service = CaregiverVisitService(db=active_db, clock=active_clock)
    rule_engine = RoutineRuleEngine(
        db=active_db,
        dispatcher=active_notifier,
        visit_service=visit_service,
        clock=active_clock,
    )
    digest_service = DailyDigestService(
        db=active_db,
        dispatcher=active_notifier,
        clock=active_clock,
    )
    tenant_tokens = TenantTokenService(db=active_db, clock=active_clock)
    billing_service = BillingEntitlementService(db=active_db, clock=active_clock)
    cost_telemetry = CostTelemetryService(db=active_db, clock=active_clock)
    owns_watchdog = watchdog is None
    active_watchdog = watchdog or DeadManWatchdog(
        db=active_db,
        external_ping_url=(
            deadman_watchdog_url
            if deadman_watchdog_url is not None
            else os.environ.get("DEADMAN_WATCHDOG_URL")
        ),
        clock=active_clock,
    )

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
    completed_ring_accounts: set[str] = set()
    received_telemetry: list[TelemetryEvent] = []
    schema_ready = False

    def require_internal_auth(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> None:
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

    def require_admin_auth(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> None:
        if not active_admin_key:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Admin API authentication not configured",
            )
        if not _verify_admin_authorization(authorization, active_admin_key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized",
                headers={"WWW-Authenticate": "Bearer"},
            )

    def require_debug_admin_auth(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> None:
        if not active_debug_ui_enabled:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
        if not active_admin_key:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Admin API authentication not configured",
            )
        if not _verify_admin_authorization(authorization, active_admin_key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized",
                headers={"WWW-Authenticate": 'Basic realm="HearthGuard Debug"'},
            )

    def require_debug_internal_auth(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> None:
        if not active_debug_ui_enabled:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
        require_internal_auth(authorization)

    async def _authorize_home(
        home_id: str,
        authorization: str | None,
        *,
        require_write: bool,
    ) -> TenantPrincipal:
        if authorization:
            parts = authorization.strip().split(None, 1)
            if (
                len(parts) == 2
                and parts[0].lower() == "bearer"
                and (parts[1].startswith("hg_home_") or parts[1].startswith("hg_org_"))
            ):
                await _ensure_schema()
                principal = await tenant_tokens.verify_token(parts[1].strip())
                if principal is None:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Invalid, expired, or revoked tenant token",
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                async with active_db.session() as session:
                    home = await session.get(HomeRow, home_id)
                target_org = home.org_id if home is not None else None
                if not principal.can_access_home(
                    home_id, target_org_id=target_org, require_write=require_write
                ):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Forbidden: token does not grant access to this home",
                    )
                return principal

        require_admin_auth(authorization)
        return TenantPrincipal(
            role="super_admin",
            org_id=None,
            home_id=None,
            token_id=None,
            label="Platform Admin",
        )

    async def require_home_read(
        home_id: str,
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> TenantPrincipal:
        return await _authorize_home(home_id, authorization, require_write=False)

    async def require_home_write(
        home_id: str,
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> TenantPrincipal:
        return await _authorize_home(home_id, authorization, require_write=True)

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
            if not active_db.is_postgres:
                await active_db.create_schema()
            schema_ready = True

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await _ensure_schema()
        yield
        if owns_ring_client:
            await active_ring_client.aclose()
        if owns_notifier and isinstance(active_notifier, TwilioRestDispatcher):
            await active_notifier.aclose()
        if owns_watchdog:
            await active_watchdog.aclose()
        if owns_db:
            await active_db.dispose()

    app = FastAPI(title="HearthGuard API", version="0.4.0", lifespan=lifespan)

    cors_origins = [
        o.strip()
        for o in os.environ.get("HEARTHGUARD_CORS_ORIGINS", web_base).split(",")
        if o.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    app.state.db = active_db
    app.state.queue = queue
    app.state.refresher = refresher
    app.state.incidents = incident_service
    app.state.visits = visit_service
    app.state.rules = rule_engine
    app.state.digests = digest_service
    app.state.tenant_tokens = tenant_tokens
    app.state.billing = billing_service
    app.state.cost_telemetry = cost_telemetry
    app.state.ack_signer = ack_signer
    app.state.watchdog = active_watchdog
    app.state.debug_hub = debug_hub
    app.state.received_telemetry = received_telemetry
    app.state.pending_oauth = pending_oauth

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "hearthguard-backend"}

    @app.get("/readyz")
    async def readyz() -> dict[str, Any]:
        await _ensure_schema()
        async with active_db.session() as session:
            await session.execute(text("SELECT 1"))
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

        parsed_wh = parse_ring_webhook_payload(payload)
        req_id = parsed_wh.request_id
        event_type = parsed_wh.event_type
        sub_type = parsed_wh.sub_type
        camera_id = parsed_wh.camera_id
        now_ms = active_clock.now_ms()

        job_type: str | None = None
        if event_type == "motion_detected" and sub_type == "human" and camera_id is not None:
            job_type = "motion_human"

        entitlement_blocked = False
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

            if job_type is not None and home_id != "unassigned":
                decision = await billing_service.check_home_entitlement(home_id)
                if not decision.allowed:
                    job_type = None
                    entitlement_blocked = True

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

        if home_id != "unassigned":
            await rule_engine.record_webhook_heartbeat(
                home_id=home_id,
                event_type=event_type,
                now_ms=now_ms,
            )

        logger.info(
            "ring_webhook_accepted",
            request_id=req_id or None,
            event_type=event_type,
            sub_type=sub_type or None,
            camera_id=camera_id,
            job_id=job_id,
            entitlement_blocked=entitlement_blocked,
        )
        return {
            "status": "accepted",
            "request_id": req_id or None,
            "job_id": job_id,
            "entitlement_blocked": entitlement_blocked,
        }

    @app.get("/auth/ring/start", dependencies=[Depends(require_admin_auth)])
    async def ring_oauth_start(
        home_id: str = Query(..., min_length=1),
        org_id: str = Query(default="family_default"),
    ) -> dict[str, str]:
        """Start Partner-initiated Ring OAuth 2.0 PKCE S256 linking flow (ADR-004)."""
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

    @app.post("/auth/ring/token", status_code=status.HTTP_200_OK)
    async def ring_oneway_token_exchange(request: Request) -> dict[str, Any]:
        """Ring-Driven Token Exchange URL: receive Ring's auth code and trade it immediately."""
        await _ensure_schema()
        if not _has_real_ring_oauth_creds(active_auth_config):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Ring OAuth credentials not configured",
            )

        raw_body = await request.body()
        content_type = request.headers.get("content-type", "").lower()
        code = ""
        client_id = ""
        if "application/json" in content_type:
            try:
                parsed_json = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid JSON payload",
                ) from exc
            if isinstance(parsed_json, dict):
                code = str(parsed_json.get("code") or "").strip()
                client_id = str(parsed_json.get("client_id") or "").strip()
        else:
            parsed_form = parse_qs(raw_body.decode("utf-8", errors="ignore"))
            code = str((parsed_form.get("code") or [""])[0]).strip()
            client_id = str((parsed_form.get("client_id") or [""])[0]).strip()

        if not client_id or not hmac.compare_digest(
            client_id.encode("utf-8"), active_auth_config.client_id.encode("utf-8")
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Ring client_id",
            )
        if not code:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Missing authorization code",
            )

        try:
            token_resp = await active_ring_client.exchange_ring_initiated_code(
                auth_config=active_auth_config,
                code=code,
            )
        except RingAuthError as exc:
            logger.warning("ring_oneway_token_exchange_failed", error=str(exc))
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Ring authorization code exchange failed",
            ) from exc

        ring_account_id = ""
        try:
            ring_account_id = await active_ring_client.get_current_user_account_id(
                token_resp.access_token
            )
        except Exception as exc:
            logger.warning("ring_users_me_lookup_failed", error=str(exc))
            ring_account_id = (token_resp.ring_account_id or "").strip()
        if not ring_account_id:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to resolve Ring account ID",
            )

        now_ms = active_clock.now_ms()
        async with active_db.session() as session, session.begin():
            existing_acct = await session.get(RingAccountRow, ring_account_id)
            if existing_acct is not None:
                home_id = existing_acct.home_id
                org_id = existing_acct.org_id
            else:
                digest = hashlib.sha256(ring_account_id.encode("utf-8")).hexdigest()[:12]
                home_id = f"home_ring_{digest}"
                org_id = "family_default"
                if await session.get(HomeRow, home_id) is None:
                    session.add(
                        HomeRow(
                            home_id=home_id,
                            org_id=org_id,
                            display_name="Ring Home",
                            created_at_ms=now_ms,
                            updated_at_ms=now_ms,
                        )
                    )

        stored = await refresher.store_linked_account(
            ring_account_id=ring_account_id,
            home_id=home_id,
            org_id=org_id,
            token_response=token_resp,
            linking_mode="ring_initiated",
        )

        synced: list[dict[str, Any]] = []
        try:
            synced = await _sync_account_devices(ring_account_id)
        except Exception as exc:
            logger.warning(
                "ring_oneway_initial_device_sync_deferred",
                ring_account_id=ring_account_id,
                error=str(exc),
            )

        logger.info(
            "ring_oneway_token_exchanged",
            ring_account_id=stored.ring_account_id,
            home_id=stored.home_id,
            token_version=stored.token_version,
            cameras_synced=len(synced),
        )
        return {
            "status": "ok",
            "mode": "ring_initiated",
            "ring_account_id": stored.ring_account_id,
            "home_id": stored.home_id,
            "token_version": stored.token_version,
            "cameras_synced": len(synced),
        }

    async def _resolve_ring_link_account(nonce: str, time: str) -> RingAccountRow:
        await _ensure_schema()
        if not hmac_secret:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Webhook HMAC secret not configured",
            )

        async with active_db.session() as session:
            active_accounts = list(
                (
                    await session.execute(
                        select(RingAccountRow)
                        .where(RingAccountRow.auth_status == "ACTIVE")
                        .order_by(RingAccountRow.updated_at_ms.desc())
                    )
                ).scalars()
            )

        strategy = RingInitiatedLinkingStrategy()
        matched_account_id = strategy.match_account_id(
            nonce=nonce,
            time_str=time,
            candidate_account_ids=[a.ring_account_id for a in active_accounts],
            hmac_secret=hmac_secret,
            now_ms=active_clock.now_ms(),
        )
        if matched_account_id is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired Ring link nonce",
            )
        return next(a for a in active_accounts if a.ring_account_id == matched_account_id)

    async def _complete_ring_integration_and_sync(
        acct: RingAccountRow,
        nonce: str,
    ) -> tuple[str, list[dict[str, Any]]]:
        tok = await refresher.read_access_token(acct.ring_account_id)
        try:
            integration_status = await active_ring_client.complete_app_integration(
                tok.access_token,
                account_identifier=acct.home_id,
                nonce=nonce,
            )
        except RingUnauthorizedError:
            recovery = await refresher.recover_after_401(
                acct.ring_account_id, failed_token_version=tok.token_version
            )
            if (
                recovery.status not in (RefreshStatus.ROTATED, RefreshStatus.ALREADY_ROTATED)
                or not recovery.access_token
            ):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=f"Ring account requires re-authentication ({recovery.status.value})",
                ) from None
            try:
                integration_status = await active_ring_client.complete_app_integration(
                    recovery.access_token,
                    account_identifier=acct.home_id,
                    nonce=nonce,
                )
            except RingAuthError as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Ring app-integration activation failed",
                ) from exc
        except RingAuthError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Ring app-integration activation failed",
            ) from exc

        synced = await _sync_account_devices(acct.ring_account_id)
        completed_ring_accounts.add(acct.ring_account_id)
        logger.info(
            "ring_app_integration_completed",
            ring_account_id=acct.ring_account_id,
            home_id=acct.home_id,
            integration_status=integration_status,
            cameras_synced=len(synced),
        )
        return integration_status, synced

    @app.get("/auth/ring/link")
    async def ring_oneway_account_link(
        request: Request,
        nonce: str = Query(..., min_length=1),
        time: str = Query(..., min_length=1),
        response_format: str | None = Query(default=None, alias="format"),
    ) -> Response:
        """Ring-Driven Account Link URL: read-only HMAC nonce verification + activation view."""
        matched_acct = await _resolve_ring_link_account(nonce=nonce, time=time)
        async with active_db.session() as session:
            cameras = list(
                (
                    await session.execute(
                        select(CameraRow)
                        .where(CameraRow.ring_account_id == matched_acct.ring_account_id)
                        .order_by(CameraRow.room_name.asc())
                    )
                ).scalars()
            )
        already_completed = matched_acct.ring_account_id in completed_ring_accounts or (
            len(cameras) > 0
        )

        accept = request.headers.get("accept", "").lower()
        wants_json = response_format == "json" or (
            "application/json" in accept and "text/html" not in accept
        )
        if wants_json:
            return JSONResponse(
                content={
                    "status": "completed" if already_completed else "linked",
                    "mode": "ring_initiated",
                    "ring_account_id": matched_acct.ring_account_id,
                    "home_id": matched_acct.home_id,
                    "camera_count": len(cameras),
                    "cameras": [
                        {
                            "camera_id": c.camera_id,
                            "room_name": c.room_name,
                            "power_source": c.power_source,
                            "online_status": c.online_status,
                        }
                        for c in cameras
                    ],
                },
                headers={"Cache-Control": "no-store"},
            )

        home_url = f"{api_base.rstrip('/')}/auth/ring/home"
        html_doc = _render_ring_link_html(
            home_id=matched_acct.home_id,
            camera_names=[c.room_name for c in cameras],
            home_url=home_url,
            nonce="" if already_completed else nonce,
            time_str="" if already_completed else time,
            completed=already_completed,
        )
        return HTMLResponse(content=html_doc, headers={"Cache-Control": "no-store"})

    @app.post("/auth/ring/link/complete")
    async def ring_oneway_account_link_complete(request: Request) -> Response:
        """Complete Ring two-step app-integrations activation (POST -> PATCH completed) and sync cameras."""
        raw_body = await request.body()
        content_type = request.headers.get("content-type", "").lower()
        nonce = ""
        time_str = ""
        is_json_body = "application/json" in content_type
        if is_json_body:
            try:
                parsed_json = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid JSON payload",
                ) from exc
            if isinstance(parsed_json, dict):
                nonce = str(parsed_json.get("nonce") or "").strip()
                time_str = str(parsed_json.get("time") or "").strip()
        else:
            parsed_form = parse_qs(raw_body.decode("utf-8", errors="ignore"))
            nonce = str((parsed_form.get("nonce") or [""])[0]).strip()
            time_str = str((parsed_form.get("time") or [""])[0]).strip()

        if not nonce or not time_str:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Missing nonce or time",
            )

        matched_acct = await _resolve_ring_link_account(nonce=nonce, time=time_str)
        async with active_db.session() as session:
            existing_cam_count = len(
                (
                    await session.execute(
                        select(CameraRow.camera_id).where(
                            CameraRow.ring_account_id == matched_acct.ring_account_id
                        )
                    )
                )
                .scalars()
                .all()
            )
        if matched_acct.ring_account_id in completed_ring_accounts or existing_cam_count > 0:
            synced = await _sync_account_devices(matched_acct.ring_account_id)
            completed_ring_accounts.add(matched_acct.ring_account_id)
            integration_status = "completed"
        else:
            integration_status, synced = await _complete_ring_integration_and_sync(
                matched_acct, nonce=nonce
            )

        accept = request.headers.get("accept", "").lower()
        wants_json = is_json_body or ("application/json" in accept and "text/html" not in accept)
        if wants_json:
            return JSONResponse(
                content={
                    "status": integration_status,
                    "mode": "ring_initiated",
                    "ring_account_id": matched_acct.ring_account_id,
                    "home_id": matched_acct.home_id,
                    "camera_count": len(synced),
                    "cameras": synced,
                },
                headers={"Cache-Control": "no-store"},
            )

        home_url = f"{api_base.rstrip('/')}/auth/ring/home"
        html_doc = _render_ring_link_html(
            home_id=matched_acct.home_id,
            camera_names=[str(c.get("name") or c.get("device_id") or "") for c in synced],
            home_url=home_url,
            completed=True,
        )
        return HTMLResponse(content=html_doc, headers={"Cache-Control": "no-store"})

    @app.get("/auth/ring/home", response_class=HTMLResponse)
    async def ring_app_homepage() -> HTMLResponse:
        """Ring App Homepage URL: public video-only status and connection info page."""
        return HTMLResponse(
            content=_render_ring_home_html(web_base=web_base),
            headers={"Cache-Control": "no-store"},
        )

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

    @app.post(
        "/v1/ring/accounts/{ring_account_id}/sync-devices",
        dependencies=[Depends(require_admin_auth)],
    )
    async def sync_ring_devices(ring_account_id: str) -> dict[str, Any]:
        cameras = await _sync_account_devices(ring_account_id)
        return {"ring_account_id": ring_account_id, "cameras": cameras}

    @app.get("/v1/homes/{home_id}/cameras", dependencies=[Depends(require_home_read)])
    async def list_home_cameras(home_id: str) -> dict[str, Any]:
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
                    "zones": json.loads(r.zones_json),
                    "warnings": json.loads(r.warnings_json),
                }
                for r in rows
            ],
        }

    @app.put(
        "/v1/homes/{home_id}/cameras/{camera_id}/zones",
        dependencies=[Depends(require_home_write)],
    )
    async def update_camera_zones(
        home_id: str,
        camera_id: str,
        body: CameraZonesUpdateRequest,
    ) -> dict[str, Any]:
        """Save perspective-safe camera zones drawn in the setup PWA."""
        await _ensure_schema()
        now_ms = active_clock.now_ms()
        serialized = json.dumps([z.model_dump(mode="json") for z in body.zones])
        async with active_db.session() as session, session.begin():
            home = await session.get(HomeRow, home_id)
            if home is None:
                session.add(
                    HomeRow(
                        home_id=home_id,
                        display_name=home_id,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                )
            cam = await session.get(CameraRow, camera_id)
            if cam is None:
                cam = CameraRow(
                    camera_id=camera_id,
                    home_id=home_id,
                    room_name=camera_id,
                    zones_json=serialized,
                    created_at_ms=now_ms,
                    updated_at_ms=now_ms,
                )
                session.add(cam)
            else:
                if cam.home_id != home_id:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found in home"
                    )
                cam.zones_json = serialized
                cam.updated_at_ms = now_ms
        return {"home_id": home_id, "camera_id": camera_id, "zone_count": len(body.zones)}

    @app.get("/v1/homes/{home_id}/state", dependencies=[Depends(require_home_read)])
    async def get_home_state(home_id: str) -> dict[str, Any]:
        await _ensure_schema()
        async with active_db.session() as session:
            st = await session.get(HomeStateRow, home_id)
        if st is None:
            return {
                "home_id": home_id,
                "occupancy_state": "HOME_OCCUPIED",
                "last_known_room": None,
                "last_human_activity_ms": None,
                "manual_away_until_ms": None,
            }
        return {
            "home_id": st.home_id,
            "occupancy_state": st.occupancy_state,
            "state_since_ms": st.state_since_ms,
            "last_known_room": st.last_known_room,
            "last_human_activity_ms": st.last_human_activity_ms,
            "manual_away_until_ms": st.manual_away_until_ms,
        }

    @app.post("/v1/homes/{home_id}/away", dependencies=[Depends(require_home_write)])
    async def set_home_manual_away(home_id: str, body: ManualAwayRequest) -> dict[str, Any]:
        await _ensure_schema()
        st = await rule_engine.set_manual_away(home_id=home_id, until_ms=body.until_ms)
        return {
            "home_id": home_id,
            "occupancy_state": st.occupancy_state,
            "manual_away_until_ms": st.manual_away_until_ms,
        }

    @app.post(
        "/v1/homes/{home_id}/schedules",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_home_write)],
    )
    async def upsert_caregiver_schedule(
        home_id: str, body: CaregiverScheduleCreateRequest
    ) -> dict[str, Any]:
        await _ensure_schema()
        now_ms = active_clock.now_ms()
        sid = body.schedule_id or str(uuid4())
        async with active_db.session() as session, session.begin():
            if await session.get(HomeRow, home_id) is None:
                session.add(
                    HomeRow(
                        home_id=home_id,
                        display_name=home_id,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                )
            row = await session.get(CaregiverScheduleRow, sid)
            if row is None:
                session.add(
                    CaregiverScheduleRow(
                        schedule_id=sid,
                        home_id=home_id,
                        label=body.label,
                        days_of_week_json=json.dumps(body.days_of_week),
                        start_local_hhmm=body.start_local_hhmm,
                        end_local_hhmm=body.end_local_hhmm,
                        late_grace_minutes=body.late_grace_minutes,
                        min_duration_minutes=body.min_duration_minutes,
                        alert_on_late_or_missed=body.alert_on_late_or_missed,
                        enabled=body.enabled,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                )
            else:
                if row.home_id != home_id:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Schedule not found in home",
                    )
                row.label = body.label
                row.days_of_week_json = json.dumps(body.days_of_week)
                row.start_local_hhmm = body.start_local_hhmm
                row.end_local_hhmm = body.end_local_hhmm
                row.late_grace_minutes = body.late_grace_minutes
                row.min_duration_minutes = body.min_duration_minutes
                row.alert_on_late_or_missed = body.alert_on_late_or_missed
                row.enabled = body.enabled
                row.updated_at_ms = now_ms
        return {"schedule_id": sid, "home_id": home_id, "label": body.label}

    @app.get("/v1/homes/{home_id}/schedules", dependencies=[Depends(require_home_read)])
    async def list_caregiver_schedules(home_id: str) -> dict[str, Any]:
        await _ensure_schema()
        async with active_db.session() as session:
            rows = list(
                (
                    await session.execute(
                        select(CaregiverScheduleRow).where(CaregiverScheduleRow.home_id == home_id)
                    )
                ).scalars()
            )
        return {
            "home_id": home_id,
            "schedules": [
                {
                    "schedule_id": r.schedule_id,
                    "label": r.label,
                    "days_of_week": json.loads(r.days_of_week_json),
                    "start_local_hhmm": r.start_local_hhmm,
                    "end_local_hhmm": r.end_local_hhmm,
                    "late_grace_minutes": r.late_grace_minutes,
                    "min_duration_minutes": r.min_duration_minutes,
                    "enabled": r.enabled,
                }
                for r in rows
            ],
        }

    @app.get("/v1/homes/{home_id}/visits", dependencies=[Depends(require_home_read)])
    async def list_caregiver_visits(home_id: str) -> dict[str, Any]:
        await _ensure_schema()
        async with active_db.session() as session:
            rows = list(
                (
                    await session.execute(
                        select(CaregiverVisitRow)
                        .where(CaregiverVisitRow.home_id == home_id)
                        .order_by(CaregiverVisitRow.arrived_at_ms.desc())
                        .limit(50)
                    )
                ).scalars()
            )
        return {
            "home_id": home_id,
            "visits": [
                {
                    "visit_id": r.visit_id,
                    "schedule_id": r.schedule_id,
                    "arrived_at_ms": r.arrived_at_ms,
                    "departed_at_ms": r.departed_at_ms,
                    "duration_minutes": (
                        round((r.departed_at_ms - r.arrived_at_ms) / 60_000.0, 1)
                        if r.departed_at_ms is not None
                        else None
                    ),
                    "peak_concurrent_persons": r.peak_concurrent_persons,
                    "status": r.status,
                    "notes": r.notes,
                }
                for r in rows
            ],
        }

    @app.get("/v1/homes/{home_id}/alerts", dependencies=[Depends(require_home_read)])
    async def list_home_activity_alerts(home_id: str) -> dict[str, Any]:
        await _ensure_schema()
        async with active_db.session() as session:
            rows = list(
                (
                    await session.execute(
                        select(ActivityAlertRow)
                        .where(ActivityAlertRow.home_id == home_id)
                        .order_by(ActivityAlertRow.sent_at_ms.desc())
                        .limit(50)
                    )
                ).scalars()
            )
        return {
            "home_id": home_id,
            "alerts": [
                {
                    "alert_id": r.alert_id,
                    "rule_type": r.rule_type,
                    "severity": r.severity,
                    "message": r.message,
                    "sent_at_ms": r.sent_at_ms,
                }
                for r in rows
            ],
        }

    @app.get("/v1/homes/{home_id}/digests", dependencies=[Depends(require_home_read)])
    async def list_home_digests(home_id: str) -> dict[str, Any]:
        await _ensure_schema()
        async with active_db.session() as session:
            rows = list(
                (
                    await session.execute(
                        select(DailyDigestRow)
                        .where(DailyDigestRow.home_id == home_id)
                        .order_by(DailyDigestRow.local_date.desc())
                        .limit(30)
                    )
                ).scalars()
            )
        return {
            "home_id": home_id,
            "digests": [
                {
                    "digest_id": r.digest_id,
                    "local_date": r.local_date,
                    "summary_text": r.summary_text,
                    "metrics": json.loads(r.metrics_json),
                    "delivered_channels": json.loads(r.delivered_channels_json),
                    "sent_at_ms": r.sent_at_ms,
                }
                for r in rows
            ],
        }

    # --- Phase 2: Contacts, Incidents, POST-Only Signed Ack, Twilio Webhooks & Dead-Man ---

    @app.post(
        "/v1/homes/{home_id}/contacts",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_home_write)],
    )
    async def upsert_home_contact(home_id: str, body: ContactCreateRequest) -> dict[str, Any]:
        await _ensure_schema()
        now_ms = active_clock.now_ms()
        cid = body.contact_id or str(uuid4())
        async with active_db.session() as session, session.begin():
            home = await session.get(HomeRow, home_id)
            if home is None:
                session.add(
                    HomeRow(
                        home_id=home_id,
                        display_name=home_id,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                )
            existing = await session.get(ContactRow, cid)
            if existing is None:
                session.add(
                    ContactRow(
                        contact_id=cid,
                        home_id=home_id,
                        display_name=body.display_name,
                        phone_e164=body.phone_e164,
                        email=body.email,
                        push_subscription_json=body.push_subscription_json,
                        priority_order=body.priority_order,
                        channels_json=json.dumps(body.channels),
                        quiet_hours_start_local=body.quiet_hours_start_local,
                        quiet_hours_end_local=body.quiet_hours_end_local,
                        enabled=body.enabled,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                )
            else:
                if existing.home_id != home_id:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Contact not found in home",
                    )
                existing.display_name = body.display_name
                existing.phone_e164 = body.phone_e164
                existing.email = body.email
                existing.push_subscription_json = body.push_subscription_json
                existing.priority_order = body.priority_order
                existing.channels_json = json.dumps(body.channels)
                existing.quiet_hours_start_local = body.quiet_hours_start_local
                existing.quiet_hours_end_local = body.quiet_hours_end_local
                existing.enabled = body.enabled
                existing.updated_at_ms = now_ms
        return {"contact_id": cid, "home_id": home_id, "priority_order": body.priority_order}

    @app.get("/v1/homes/{home_id}/contacts", dependencies=[Depends(require_home_read)])
    async def list_home_contacts(home_id: str) -> dict[str, Any]:
        await _ensure_schema()
        async with active_db.session() as session:
            rows = (
                (
                    await session.execute(
                        select(ContactRow)
                        .where(ContactRow.home_id == home_id)
                        .order_by(ContactRow.priority_order.asc())
                    )
                )
                .scalars()
                .all()
            )
        return {
            "home_id": home_id,
            "contacts": [
                {
                    "contact_id": r.contact_id,
                    "display_name": r.display_name,
                    "phone_e164": r.phone_e164,
                    "priority_order": r.priority_order,
                    "channels": json.loads(r.channels_json),
                    "enabled": r.enabled,
                }
                for r in rows
            ],
        }

    @app.get("/v1/homes/{home_id}/incidents", dependencies=[Depends(require_home_read)])
    async def list_home_incidents(home_id: str) -> dict[str, Any]:
        await _ensure_schema()
        async with active_db.session() as session:
            rows = (
                (
                    await session.execute(
                        select(IncidentRow)
                        .where(IncidentRow.home_id == home_id)
                        .order_by(IncidentRow.created_at_ms.desc())
                        .limit(50)
                    )
                )
                .scalars()
                .all()
            )
        return {
            "home_id": home_id,
            "incidents": [
                {
                    "incident_id": r.incident_id,
                    "camera_id": r.camera_id,
                    "room_name": r.room_name,
                    "down_tier": r.down_tier,
                    "status": r.status,
                    "stood_back_up_at_ms": r.stood_back_up_at_ms,
                    "ack_action": r.ack_action,
                    "acked_by": r.acked_by,
                    "acked_channel": r.acked_channel,
                    "created_at_ms": r.created_at_ms,
                }
                for r in rows
            ],
        }

    @app.post(
        "/v1/telemetry",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(require_internal_auth)],
    )
    async def ingest_telemetry(event: TelemetryEvent) -> dict[str, Any]:
        """Receive ADR-005 TelemetryEvents, persist them, and drive incident escalation."""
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
        await rule_engine.sync_telemetry(event)
        incident = await incident_service.handle_telemetry_event(event)
        logger.info(
            "telemetry_event_ingested",
            event_type=event.event_type.value,
            home_id=event.home_id,
            camera_id=event.camera_id,
            down_tier=event.down_tier.value,
            incident_id=incident.incident_id if incident is not None else None,
        )
        return {
            "status": "accepted",
            "event_id": event.event_id,
            "incident_id": incident.incident_id if incident is not None else None,
        }

    @app.post(
        "/v1/internal/scheduler/tick",
        dependencies=[Depends(require_internal_auth)],
    )
    async def scheduler_tick() -> dict[str, int]:
        """Run missing-activity rules, caregiver schedule checks, and 8 PM local daily digests."""
        await _ensure_schema()
        alerts = await rule_engine.evaluate_all_homes()
        digests = await digest_service.deliver_due_digests()
        return {"alerts_fired": len(alerts), "digests_delivered": len(digests)}

    @app.post(
        "/v1/internal/escalations/tick",
        dependencies=[Depends(require_internal_auth)],
    )
    async def tick_escalations() -> dict[str, int]:
        await _ensure_schema()
        dispatched = await incident_service.tick_escalations()
        return {"dispatched": dispatched}

    @app.post(
        "/v1/internal/deadman/beat",
        dependencies=[Depends(require_internal_auth)],
    )
    async def deadman_beat(body: DeadManBeatRequest) -> dict[str, Any]:
        await _ensure_schema()
        ext_ok = await active_watchdog.beat(body.service_name, details=body.details)
        return {"service_name": body.service_name, "external_ping_ok": ext_ok}

    @app.get(
        "/v1/internal/deadman/status",
        dependencies=[Depends(require_admin_auth)],
    )
    async def deadman_status() -> dict[str, Any]:
        await _ensure_schema()
        statuses = await active_watchdog.evaluate_health()
        return {
            "services": [
                {
                    "service_name": s.service_name,
                    "last_heartbeat_ms": s.last_heartbeat_ms,
                    "age_sec": s.age_sec,
                    "stale": s.stale,
                    "external_ping_ok": s.external_ping_ok,
                }
                for s in statuses
            ]
        }

    # --- POST-Only Signed Incident Ack Endpoints (SMS Link-Preview Safe) ---

    @app.get("/ack/{token}")
    async def get_ack_incident_view(token: str, response: Response) -> dict[str, Any]:
        """Read-only incident card & face-blurred frames; NEVER mutates state on GET."""
        await _ensure_schema()
        try:
            claims = ack_signer.verify(token, now_ms=active_clock.now_ms())
        except AckTokenError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

        view = await incident_service.record_media_view(
            incident_id=claims.incident_id,
            actor=f"{claims.contact_name} ({claims.contact_id})",
            action="view_incident",
            channel="web_ack",
        )
        if view is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found")
        response.headers["Cache-Control"] = "no-store"
        return {
            "incident_id": view.incident_id,
            "room_name": view.room_name,
            "down_tier": view.down_tier,
            "status": view.status,
            "resident_display_name": view.resident_display_name,
            "resident_phone_e164": view.resident_phone_e164,
            "stood_back_up_at_ms": view.stood_back_up_at_ms,
            "ack_action": view.ack_action,
            "acked_by": view.acked_by,
            "acked_channel": view.acked_channel,
            "acked_at_ms": view.acked_at_ms,
            "blurred_frames_b64": view.blurred_frames_b64,
            "created_at_ms": view.created_at_ms,
            "disclaimer": view.disclaimer,
            "viewer_contact_name": claims.contact_name,
        }

    @app.post("/ack/{token}")
    async def submit_ack_incident(token: str, body: AckSubmitRequest) -> dict[str, Any]:
        """Explicit POST mutation to acknowledge incident and halt escalation immediately."""
        await _ensure_schema()
        try:
            claims = ack_signer.verify(token, now_ms=active_clock.now_ms())
        except AckTokenError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

        updated = await incident_service.acknowledge_incident(
            incident_id=claims.incident_id,
            action=body.action,
            actor=claims.contact_name,
            channel="web_ack",
        )
        if updated is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found")
        return {
            "incident_id": updated.incident_id,
            "status": updated.status,
            "ack_action": updated.ack_action,
            "acked_by": updated.acked_by,
            "acked_channel": updated.acked_channel,
            "acked_at_ms": updated.acked_at_ms,
        }

    # --- Twilio Delivery Receipt & Voice DTMF Webhooks (X-Twilio-Signature Verified) ---

    async def _parse_and_verify_twilio_form(
        request: Request,
        x_twilio_signature: str | None,
    ) -> dict[str, str]:
        if not active_twilio_token:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Twilio webhook authentication not configured",
            )
        raw_body = (await request.body()).decode("utf-8", errors="ignore")
        form_params = {k: v[0] for k, v in parse_qs(raw_body, keep_blank_values=True).items()}
        if not verify_twilio_signature(
            request_url=str(request.url),
            form_params=form_params,
            signature_header=x_twilio_signature,
            auth_token=active_twilio_token,
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Twilio signature",
            )
        return form_params

    @app.post("/webhooks/twilio/status", status_code=status.HTTP_200_OK)
    async def twilio_status_webhook(
        request: Request,
        x_twilio_signature: str | None = Header(default=None, alias="X-Twilio-Signature"),
    ) -> dict[str, Any]:
        await _ensure_schema()
        form = await _parse_and_verify_twilio_form(request, x_twilio_signature)
        sid = form.get("MessageSid") or form.get("CallSid") or ""
        delivery_status = form.get("MessageStatus") or form.get("CallStatus") or "UNKNOWN"
        error_msg = form.get("ErrorCode") or form.get("ErrorMessage")
        matched = False
        if sid:
            matched = await incident_service.handle_twilio_status_callback(
                provider_sid=sid,
                delivery_status=delivery_status,
                error_message=error_msg,
            )
        return {"status": "ok", "matched": matched}

    @app.post("/webhooks/twilio/voice/{incident_id}")
    async def twilio_voice_prompt(
        incident_id: str,
        request: Request,
        contact_id: str = Query(default=""),
        x_twilio_signature: str | None = Header(default=None, alias="X-Twilio-Signature"),
    ) -> Response:
        await _ensure_schema()
        await _parse_and_verify_twilio_form(request, x_twilio_signature)
        async with active_db.session() as session:
            inc = await session.get(IncidentRow, incident_id)
        if inc is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found")
        dtmf_url = f"{api_base}/webhooks/twilio/dtmf/{incident_id}?contact_id={contact_id}"
        twiml = render_escalation_twiml(
            resident_name=inc.resident_display_name,
            room_name=inc.room_name,
            dtmf_action_url=dtmf_url,
        )
        return Response(content=twiml, media_type="application/xml")

    @app.post("/webhooks/twilio/dtmf/{incident_id}")
    async def twilio_voice_dtmf(
        incident_id: str,
        request: Request,
        contact_id: str = Query(default=""),
        x_twilio_signature: str | None = Header(default=None, alias="X-Twilio-Signature"),
    ) -> Response:
        await _ensure_schema()
        form = await _parse_and_verify_twilio_form(request, x_twilio_signature)
        digits = form.get("Digits", "").strip()
        async with active_db.session() as session:
            inc = await session.get(IncidentRow, incident_id)
            contact = await session.get(ContactRow, contact_id) if contact_id else None
        if inc is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found")

        actor = contact.display_name if contact is not None else (form.get("To") or "Voice Contact")
        if digits == "1":
            await incident_service.acknowledge_incident(
                incident_id=incident_id,
                action="i_have_got_it",
                actor=actor,
                channel="voice_dtmf",
            )
        elif digits == "2":
            await incident_service.acknowledge_incident(
                incident_id=incident_id,
                action="false_alarm",
                actor=actor,
                channel="voice_dtmf",
            )
        twiml = render_dtmf_response_twiml(digits=digits, resident_name=inc.resident_display_name)
        return Response(content=twiml, media_type="application/xml")

    # --- Phase 4: Multi-Tenant Scoped Tokens, Entitlements, Cost Telemetry, Consent & Certify ---

    @app.post(
        "/v1/homes/{home_id}/tokens",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_home_write)],
    )
    async def create_home_token(home_id: str, body: TenantTokenCreateRequest) -> dict[str, Any]:
        """Mint a scoped family_admin or family_viewer token restricted strictly to `home_id`."""
        await _ensure_schema()
        if body.role not in ("family_admin", "family_viewer"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Home tokens must have role 'family_admin' or 'family_viewer'",
            )
        issued = await tenant_tokens.issue_token(
            home_id=home_id,
            role=body.role,
            label=body.label,
            ttl_days=body.ttl_days,
        )
        return {
            "token_id": issued.token_id,
            "token": issued.raw_token,
            "token_prefix": issued.token_prefix,
            "home_id": issued.home_id,
            "org_id": issued.org_id,
            "role": issued.role,
            "label": issued.label,
            "expires_at_ms": issued.expires_at_ms,
        }

    @app.get("/v1/homes/{home_id}/tokens", dependencies=[Depends(require_home_read)])
    async def list_home_tokens(home_id: str) -> dict[str, Any]:
        await _ensure_schema()
        rows = await tenant_tokens.list_home_tokens(home_id)
        return {
            "home_id": home_id,
            "tokens": [
                {
                    "token_id": r.token_id,
                    "token_prefix": r.token_prefix,
                    "role": r.role,
                    "label": r.label,
                    "expires_at_ms": r.expires_at_ms,
                    "revoked_at_ms": r.revoked_at_ms,
                    "last_used_at_ms": r.last_used_at_ms,
                    "created_at_ms": r.created_at_ms,
                }
                for r in rows
            ],
        }

    @app.delete(
        "/v1/homes/{home_id}/tokens/{token_id}",
        dependencies=[Depends(require_home_write)],
    )
    async def revoke_home_token(home_id: str, token_id: str) -> dict[str, Any]:
        await _ensure_schema()
        revoked = await tenant_tokens.revoke_token(token_id, home_id=home_id)
        if not revoked:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Token not found")
        return {"status": "revoked", "token_id": token_id, "home_id": home_id}

    @app.post(
        "/v1/admin/org-tokens",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_admin_auth)],
    )
    async def create_org_token(body: OrgTokenCreateRequest) -> dict[str, Any]:
        """Mint an org_admin token restricted to homes belonging to `org_id`."""
        await _ensure_schema()
        issued = await tenant_tokens.issue_token(
            home_id=None,
            org_id=body.org_id,
            role="org_admin",
            label=body.label,
            ttl_days=body.ttl_days,
        )
        return {
            "token_id": issued.token_id,
            "token": issued.raw_token,
            "token_prefix": issued.token_prefix,
            "org_id": issued.org_id,
            "role": issued.role,
            "label": issued.label,
            "expires_at_ms": issued.expires_at_ms,
        }

    @app.get(
        "/v1/homes/{home_id}/incidents/{incident_id}/audit-log",
        dependencies=[Depends(require_home_read)],
    )
    async def get_incident_media_audit_log(home_id: str, incident_id: str) -> dict[str, Any]:
        """Return privacy audit log strictly scoped to `home_id`."""
        await _ensure_schema()
        async with active_db.session() as session:
            inc = await session.get(IncidentRow, incident_id)
            if inc is None or inc.home_id != home_id:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found in home"
                )
            rows = list(
                (
                    await session.execute(
                        select(MediaAuditLogRow)
                        .where(MediaAuditLogRow.incident_id == incident_id)
                        .order_by(MediaAuditLogRow.viewed_at_ms.asc())
                    )
                ).scalars()
            )
        return {
            "home_id": home_id,
            "incident_id": incident_id,
            "entries": [
                {
                    "audit_id": r.audit_id,
                    "actor": r.actor,
                    "action": r.action,
                    "channel": r.channel,
                    "viewed_at_ms": r.viewed_at_ms,
                }
                for r in rows
            ],
        }

    @app.get("/v1/homes/{home_id}/entitlement", dependencies=[Depends(require_home_read)])
    async def get_home_entitlement(home_id: str) -> dict[str, Any]:
        await _ensure_schema()
        decision = await billing_service.check_home_entitlement(home_id)
        return {
            "home_id": decision.home_id,
            "allowed": decision.allowed,
            "billing_provider": decision.billing_provider,
            "plan_tier": decision.plan_tier,
            "entitlement_status": decision.entitlement_status,
            "max_cameras": decision.max_cameras,
            "monthly_price_cents": decision.monthly_price_cents,
            "reason": decision.reason,
        }

    @app.put("/v1/homes/{home_id}/entitlement", dependencies=[Depends(require_admin_auth)])
    async def put_home_entitlement(home_id: str, body: EntitlementUpdateRequest) -> dict[str, Any]:
        await _ensure_schema()
        await billing_service.upsert_entitlement(
            home_id=home_id,
            org_id=body.org_id,
            billing_provider=body.billing_provider,
            plan_tier=body.plan_tier,
            entitlement_status=body.entitlement_status,
            external_subscription_id=body.external_subscription_id,
            max_cameras=body.max_cameras,
            monthly_price_cents=body.monthly_price_cents,
            trial_ends_at_ms=body.trial_ends_at_ms,
            current_period_end_ms=body.current_period_end_ms,
        )
        decision = await billing_service.check_home_entitlement(home_id)
        return {
            "home_id": decision.home_id,
            "allowed": decision.allowed,
            "billing_provider": decision.billing_provider,
            "plan_tier": decision.plan_tier,
            "entitlement_status": decision.entitlement_status,
            "max_cameras": decision.max_cameras,
            "monthly_price_cents": decision.monthly_price_cents,
            "reason": decision.reason,
        }

    @app.post(
        "/v1/homes/{home_id}/consent",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_home_write)],
    )
    async def record_home_consent(home_id: str, body: ConsentRecordRequest) -> dict[str, Any]:
        await _ensure_schema()
        now_ms = active_clock.now_ms()
        cid = str(uuid4())
        async with active_db.session() as session, session.begin():
            if await session.get(HomeRow, home_id) is None:
                session.add(
                    HomeRow(
                        home_id=home_id,
                        display_name=home_id,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                )
            session.add(
                ConsentRecordRow(
                    consent_id=cid,
                    home_id=home_id,
                    consent_type=body.consent_type,
                    policy_version=body.policy_version,
                    accepted_by=body.accepted_by,
                    accepted_at_ms=now_ms,
                    notes=body.notes,
                )
            )
        return {
            "consent_id": cid,
            "home_id": home_id,
            "consent_type": body.consent_type,
            "policy_version": body.policy_version,
            "accepted_at_ms": now_ms,
        }

    @app.get("/v1/homes/{home_id}/consents", dependencies=[Depends(require_home_read)])
    async def list_home_consents(home_id: str) -> dict[str, Any]:
        await _ensure_schema()
        async with active_db.session() as session:
            rows = list(
                (
                    await session.execute(
                        select(ConsentRecordRow)
                        .where(ConsentRecordRow.home_id == home_id)
                        .order_by(ConsentRecordRow.accepted_at_ms.desc())
                    )
                ).scalars()
            )
        return {
            "home_id": home_id,
            "consents": [
                {
                    "consent_id": r.consent_id,
                    "consent_type": r.consent_type,
                    "policy_version": r.policy_version,
                    "accepted_by": r.accepted_by,
                    "accepted_at_ms": r.accepted_at_ms,
                    "revoked_at_ms": r.revoked_at_ms,
                    "notes": r.notes,
                }
                for r in rows
            ],
        }

    @app.post(
        "/v1/internal/usage",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(require_internal_auth)],
    )
    async def record_internal_usage(body: UsageRecordRequest) -> dict[str, Any]:
        await _ensure_schema()
        report = await cost_telemetry.record_usage(
            home_id=body.home_id,
            org_id=body.org_id,
            inference_frames=body.inference_frames,
            inference_cpu_ms=body.inference_cpu_ms,
            rtsps_egress_mb=body.rtsps_egress_mb,
            snapshot_fetches=body.snapshot_fetches,
            sms_segments=body.sms_segments,
            voice_minutes=body.voice_minutes,
            vlm_calls=body.vlm_calls,
            billing_month=body.billing_month,
        )
        return report.to_dict()

    @app.get("/v1/homes/{home_id}/cost-telemetry", dependencies=[Depends(require_home_read)])
    async def get_home_cost_telemetry(
        home_id: str,
        billing_month: str | None = Query(default=None),
    ) -> dict[str, Any]:
        await _ensure_schema()
        report = await cost_telemetry.get_home_cost_report(home_id, billing_month=billing_month)
        return report.to_dict()

    @app.get("/v1/admin/cost-summary", dependencies=[Depends(require_admin_auth)])
    async def get_admin_cost_summary(
        billing_month: str | None = Query(default=None),
        org_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        await _ensure_schema()
        return await cost_telemetry.get_fleet_cost_summary(
            billing_month=billing_month,
            org_id=org_id,
        )

    @app.get("/v1/admin/certify-preflight", dependencies=[Depends(require_admin_auth)])
    async def get_certify_preflight() -> dict[str, Any]:
        """Automated Ring Appstore Certify & Safety launch readiness checklist."""
        report = evaluate_certify_preflight(
            is_postgres=active_db.is_postgres,
            has_internal_api_key=bool(active_internal_key),
            has_admin_api_key=bool(active_admin_key),
            has_webhook_hmac_secret=bool(hmac_secret),
            debug_ui_enabled=active_debug_ui_enabled,
            auth_config=active_auth_config,
            has_deadman_url=bool(active_watchdog.external_ping_url),
        )
        return report.to_dict()

    # --- Live Staging Debug Pose Overlay UI (explicit opt-in via HEARTHGUARD_ENABLE_DEBUG_UI) ---

    @app.get(
        "/debug/live",
        response_class=HTMLResponse,
        dependencies=[Depends(require_debug_admin_auth)],
    )
    async def debug_live_page() -> HTMLResponse:
        return HTMLResponse(content=DEBUG_LIVE_HTML, headers={"Cache-Control": "no-store"})

    @app.get("/debug/cameras", dependencies=[Depends(require_debug_admin_auth)])
    async def debug_cameras(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return {"cameras": debug_hub.list_cameras()}

    @app.get("/debug/snapshot/{camera_id}", dependencies=[Depends(require_debug_admin_auth)])
    async def debug_snapshot(camera_id: str) -> Response:
        frame = debug_hub.get(camera_id)
        if frame is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No frame available")
        return Response(
            content=frame.jpeg_bytes,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    @app.post(
        "/debug/frame/{camera_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        dependencies=[Depends(require_debug_internal_auth)],
    )
    async def debug_publish_frame(
        camera_id: str,
        request: Request,
        x_camera_state: str = Header(default="ACTIVE", alias="X-Camera-State"),
        x_person_count: int = Header(default=0, alias="X-Person-Count"),
        x_inference_ms: float = Header(default=0.0, alias="X-Inference-Ms"),
    ) -> Response:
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
