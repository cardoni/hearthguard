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

import asyncio
import base64
import contextlib
import hashlib
import hmac
import html
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import parse_qs
from uuid import uuid4

import cv2
import httpx
import numpy as np
import structlog
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, text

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
from hearthguard_backend.insights import HomeInsightsService
from hearthguard_backend.notifiers import (
    NotificationDispatcher,
    TwilioRestDispatcher,
    render_dtmf_response_twiml,
    render_escalation_twiml,
    verify_twilio_signature,
)
from hearthguard_backend.oauth_auth import (
    SESSION_TOKEN_PREFIX,
    OAuthAuthError,
    OAuthAuthService,
    OAuthConfig,
    OAuthProvider,
    serialize_user_row,
)
from hearthguard_backend.reprocess import ReprocessApplyMode, ReprocessMode, ReprocessService
from hearthguard_backend.scheduler_rules import RoutineRuleEngine
from hearthguard_backend.tenant_auth import TenantPrincipal, TenantRole, TenantTokenService
from hearthguard_backend.token_refresher import RefreshStatus, RingTokenRefresher
from hearthguard_backend.visits import CaregiverVisitService
from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.config import DetectionThresholds
from hearthguard_core.crypto import TokenCipher, TokenCryptoError, generate_encryption_key_b64
from hearthguard_core.db.models import (
    ActivityAlertRow,
    AnalyzedMediaChunkRow,
    CameraLiveFrameRow,
    CameraRow,
    CaregiverScheduleRow,
    CaregiverVisitRow,
    ConsentRecordRow,
    ContactRow,
    DailyDigestRow,
    DeadManHeartbeatRow,
    HomeRow,
    HomeStateRow,
    IncidentRow,
    MediaAuditLogRow,
    RingAccountRow,
    TelemetryEventRow,
    VisionJobRow,
    WebhookDedupeRow,
)
from hearthguard_core.db.queue import DurableJobQueue
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import TelemetryEvent, ZonePolygon
from hearthguard_core.versions import get_vision_pipeline_version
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
from hearthguard_ring_client.ring_partner import (
    RingPartnerClient,
    assert_sdp_video_only,
    parse_ring_webhook_payload,
)
from hearthguard_ring_client.source import VideoOnlyViolationError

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


class HomeCreateRequest(BaseModel):
    home_id: str | None = Field(default=None, max_length=64)
    display_name: str = Field(min_length=1, max_length=128)
    org_id: str = Field(default="family_default", min_length=1, max_length=64)
    timezone: str = Field(default="America/Los_Angeles", min_length=1, max_length=64)


class HomeUpdateRequest(BaseModel):
    display_name: str = Field(min_length=1, max_length=128)
    timezone: str = Field(default="America/Los_Angeles", min_length=1, max_length=64)


class SimulationRunRequest(BaseModel):
    camera_id: str | None = Field(default=None, max_length=128)
    scenario: Literal["walk_through", "fall_drill"] = "walk_through"


class WhepOfferRequest(BaseModel):
    offer_sdp: str = Field(min_length=10, max_length=65536)


class WhepDeleteRequest(BaseModel):
    session_url: str = Field(min_length=8, max_length=2048)


class FrameIngestRequest(BaseModel):
    frame_jpeg_b64: str = Field(min_length=32, max_length=4_000_000)


class HomePreferencesUpdateRequest(BaseModel):
    morning_deadline_local: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    max_quiet_hours: float | None = Field(default=None, ge=1.0, le=16.0)
    bathroom_max_minutes: float | None = Field(default=None, ge=5.0, le=180.0)
    night_window_start_local: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    night_window_end_local: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    night_out_of_bed_max_minutes: float | None = Field(default=None, ge=5.0, le=180.0)
    night_restlessness_threshold: int | None = Field(default=None, ge=2, le=20)
    daily_digest_local: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    morning_deadline_enabled: bool | None = None
    max_quiet_hours_enabled: bool | None = None
    bathroom_dwell_enabled: bool | None = None
    night_out_of_bed_enabled: bool | None = None
    night_door_alert_enabled: bool | None = None
    night_restlessness_enabled: bool | None = None
    caregiver_schedule_alerts_enabled: bool | None = None
    daily_digest_enabled: bool | None = None
    mobility_tracking_enabled: bool | None = None
    scene_hazards_enabled: bool | None = None
    vlm_ask_enabled: bool | None = None
    incident_retention_days: int | None = Field(default=None, ge=7, le=90)


class AskHearthGuardRequest(BaseModel):
    question: str = Field(min_length=2, max_length=400)


class CameraRegisterRequest(BaseModel):
    camera_id: str | None = Field(default=None, max_length=128)
    room_name: str = Field(min_length=1, max_length=128)
    provider: Literal["lan_rtsp", "edge_device", "replay_file"] = "lan_rtsp"
    power_source: Literal["wired", "battery", "unknown"] = "wired"


class OAuthStartRequest(BaseModel):
    redirect_uri: str = Field(min_length=8, max_length=512)
    next_path: str | None = Field(default="/dashboard", max_length=256)


class OAuthCallbackRequest(BaseModel):
    code: str = Field(min_length=1, max_length=2048)
    state: str = Field(min_length=1, max_length=4096)
    redirect_uri: str = Field(min_length=8, max_length=512)
    user_json: str | None = Field(default=None, max_length=4096)


class OAuthCompleteRequest(BaseModel):
    code: str = Field(min_length=1, max_length=4096)


class OAuthIdTokenExchangeRequest(BaseModel):
    provider: OAuthProvider
    id_token: str = Field(min_length=16, max_length=8192)


class HomeUserUpsertRequest(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    display_name: str = Field(min_length=1, max_length=128)
    role: Literal["family_admin", "family_viewer"] = "family_admin"
    enabled: bool = True


class AdminUserUpsertRequest(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    display_name: str = Field(min_length=1, max_length=128)
    role: TenantRole = "family_admin"
    home_id: str | None = Field(default=None, max_length=64)
    org_id: str = Field(default="family_default", min_length=1, max_length=64)
    enabled: bool = True


class ReprocessRunCreateRequest(BaseModel):
    mode: ReprocessMode = "full_vision"
    apply_mode: ReprocessApplyMode = "dry_run"
    date_start: str | None = Field(default=None, max_length=16)
    date_end: str | None = Field(default=None, max_length=16)
    home_ids: list[str] | None = None
    respect_vlm_opt_in: bool = True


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
    dashboard_url: str = "",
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
    dash_block = '<div id="dash-cta"></div>'
    if dashboard_url.startswith(("https://", "http://")):
        safe_dash = html.escape(dashboard_url, quote=True)
        dash_block = (
            '<div id="dash-cta" style="margin:1rem 0">'
            f'<a href="{safe_dash}" style="display:inline-block;padding:.65rem 1.1rem;'
            "border-radius:8px;background:#2563eb;color:#fff;text-decoration:none;"
            'font-weight:600">Open Family Safety Dashboard</a></div>'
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
            "var dashEl=document.getElementById('dash-cta');"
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
            "statusEl.textContent='Integration completed! You can open your dashboard or return to Ring.';"
            "form.style.display='none';"
            "countEl.textContent='Connected Cameras ('+cams.length+')';"
            "if(dashEl&&res.data&&typeof res.data.dashboard_url==='string'&&"
            "(res.data.dashboard_url.indexOf('https://')===0||res.data.dashboard_url.indexOf('http://')===0)){"
            "var a=document.createElement('a');"
            "a.href=res.data.dashboard_url;"
            "a.textContent='Open Family Safety Dashboard';"
            "a.style.cssText='display:inline-block;padding:.65rem 1.1rem;border-radius:8px;background:#2563eb;color:#fff;text-decoration:none;font-weight:600;margin:0.75rem 0';"
            "dashEl.replaceChildren(a);}"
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
        f"{dash_block}"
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


def _parse_heartbeat_details(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _is_vision_heartbeat_ready(
    hb: DeadManHeartbeatRow | None,
    *,
    now_ms: int,
    max_age_ms: int,
) -> bool:
    if hb is None or hb.last_heartbeat_ms <= 0:
        return False
    if (now_ms - hb.last_heartbeat_ms) > max_age_ms:
        return False
    details = _parse_heartbeat_details(hb.details_json)
    return details.get("token_cipher_ok") is not False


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
    enable_background_tasks: bool | None = None,
    oauth_config: OAuthConfig | None = None,
    oauth_http_client: httpx.AsyncClient | None = None,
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
    reprocess_service = ReprocessService(
        db=active_db,
        digest_service=digest_service,
        clock=active_clock,
    )
    insights_service = HomeInsightsService(
        db=active_db,
        clock=active_clock,
    )
    tenant_tokens = TenantTokenService(db=active_db, clock=active_clock)
    active_oauth_config = oauth_config or OAuthConfig.from_env(
        fallback_signing_secret=active_ack_secret or active_admin_key
    )
    oauth_service = OAuthAuthService(
        db=active_db,
        config=active_oauth_config,
        clock=active_clock,
        http_client=oauth_http_client,
    )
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

    async def require_session_principal(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> TenantPrincipal:
        """Fail-closed session authenticator supporting hg_sess_*, hg_home_*, hg_org_*, and Admin Key."""
        if authorization:
            parts = authorization.strip().split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                raw_bearer = parts[1].strip()
                if raw_bearer.startswith(SESSION_TOKEN_PREFIX):
                    await _ensure_schema()
                    principal = await oauth_service.verify_session_token(raw_bearer)
                    if principal is None:
                        raise HTTPException(
                            status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Session expired or account disabled. Please sign in again.",
                            headers={"WWW-Authenticate": "Bearer"},
                        )
                    return principal
                if raw_bearer.startswith("hg_home_") or raw_bearer.startswith("hg_org_"):
                    await _ensure_schema()
                    principal = await tenant_tokens.verify_token(raw_bearer)
                    if principal is None:
                        raise HTTPException(
                            status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Invalid, expired, or revoked tenant token",
                            headers={"WWW-Authenticate": "Bearer"},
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

    async def require_super_admin_principal(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> TenantPrincipal:
        principal = await require_session_principal(authorization)
        if principal.role != "super_admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Platform administrator access required",
            )
        return principal

    async def require_platform_owner_principal(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> TenantPrincipal:
        principal = await require_session_principal(authorization)
        if not oauth_service.is_platform_owner(principal):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Platform owner account required for system-wide reprocessing",
            )
        return principal

    async def _authorize_home(
        home_id: str,
        authorization: str | None,
        *,
        require_write: bool,
    ) -> TenantPrincipal:
        principal = await require_session_principal(authorization)
        if principal.role == "super_admin":
            return principal
        await _ensure_schema()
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

    async def _ingest_telemetry_event(event: TelemetryEvent) -> IncidentRow | None:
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
                    pipeline_version=get_vision_pipeline_version(),
                    created_at_ms=now_ms,
                )
            )
        await rule_engine.sync_telemetry(event)
        return await incident_service.handle_telemetry_event(event)

    async def _ingest_usage_dict(payload: dict[str, Any]) -> None:
        await cost_telemetry.record_usage(
            home_id=str(payload["home_id"]),
            org_id=str(payload.get("org_id") or "family_default"),
            inference_frames=int(payload.get("inference_frames") or 0),
            inference_cpu_ms=int(payload.get("inference_cpu_ms") or 0),
            rtsps_egress_mb=float(payload.get("rtsps_egress_mb") or 0.0),
            snapshot_fetches=int(payload.get("snapshot_fetches") or 0),
        )

    embedded_vision_ref: list[Any] = []

    def _get_embedded_vision() -> Any:
        if not embedded_vision_ref:
            from hearthguard_vision.runtime import MultiHomeVisionRuntime, load_pose_engine_from_env

            async def _sink(ev: TelemetryEvent) -> None:
                await _ingest_telemetry_event(ev)

            embedded_vision_ref.append(
                MultiHomeVisionRuntime(
                    db=active_db,
                    engine=load_pose_engine_from_env(),
                    ring_client=active_ring_client,
                    cipher=active_cipher,
                    auth_config=active_auth_config,
                    telemetry_sink=_sink,
                    usage_sink=_ingest_usage_dict,
                    clock=active_clock,
                    worker_id="backend-fallback-vision",
                )
            )
        return embedded_vision_ref[0]

    async def _clear_camera_incident_if_none_open(home_id: str, camera_id: str) -> None:
        """Reset `CameraLiveFrameRow.camera_state` & embedded state machine once no OPEN incident remains."""
        async with active_db.session() as session, session.begin():
            still_open = (
                await session.execute(
                    select(IncidentRow.incident_id)
                    .where(
                        IncidentRow.home_id == home_id,
                        IncidentRow.camera_id == camera_id,
                        IncidentRow.status == "OPEN",
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if still_open is None:
                lf = await session.get(CameraLiveFrameRow, camera_id)
                if lf is not None and lf.camera_state == "INCIDENT":
                    lf.camera_state = "ACTIVE"
        if still_open is None and embedded_vision_ref:
            embedded_vision_ref[0].resolve_camera_incident(home_id, camera_id)

    active_bg_tasks = (
        enable_background_tasks
        if enable_background_tasks is not None
        else _parse_bool_env(
            "HEARTHGUARD_ENABLE_BACKGROUND_LOOPS",
            default=(active_db.is_postgres and clock is None),
        )
    )

    async def _background_maintenance_loop(stop_ev: asyncio.Event) -> None:
        last_esc_ms = 0
        last_beat_ms = 0
        last_rules_ms = 0
        last_hist_poll_ms = 0
        while not stop_ev.is_set():
            now_ms = active_clock.now_ms()
            try:
                if now_ms - last_esc_ms >= 10_000:
                    await incident_service.tick_escalations()
                    last_esc_ms = now_ms
                if now_ms - last_beat_ms >= 25_000:
                    await active_watchdog.beat(
                        "hearthguard-backend",
                        details={"status": "healthy"},
                    )
                    last_beat_ms = now_ms
                if now_ms - last_rules_ms >= 60_000:
                    await rule_engine.evaluate_all_homes()
                    await digest_service.deliver_due_digests()
                    await refresher.refresh_due_accounts()
                    last_rules_ms = now_ms

                # Stale-job safety net: if dedicated hearthguard-vision worker hasn't claimed a job within 5s
                async with active_db.session() as session:
                    vis_hb = await session.get(DeadManHeartbeatRow, "hearthguard-vision")
                vision_worker_fresh = _is_vision_heartbeat_ready(
                    vis_hb, now_ms=now_ms, max_age_ms=60_000
                )
                if not vision_worker_fresh:
                    rt = _get_embedded_vision()
                    await rt.process_one_job(max_created_at_ms=now_ms - 5_000)
                    if now_ms - last_hist_poll_ms >= 60_000:
                        with contextlib.suppress(Exception):
                            await rt.poll_ring_history_once()
                        last_hist_poll_ms = now_ms
            except Exception as exc:
                logger.warning("backend_maintenance_tick_error", error=str(exc))

            try:
                await asyncio.wait_for(stop_ev.wait(), timeout=3.0)
            except TimeoutError:
                continue

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await _ensure_schema()
        stop_ev = asyncio.Event()
        bg_task: asyncio.Task[None] | None = None
        if active_bg_tasks:
            bg_task = asyncio.create_task(_background_maintenance_loop(stop_ev))
        try:
            yield
        finally:
            stop_ev.set()
            if bg_task is not None:
                bg_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await bg_task
            if embedded_vision_ref:
                await embedded_vision_ref[0].aclose()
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
    app.state.reprocess = reprocess_service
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
        if camera_id is not None:
            if event_type in ("recording_available", "video_available", "clip_ready"):
                job_type = "ring_clip"
            elif event_type in (
                "motion_detected",
                "motion",
                "person_detected",
                "ding",
            ) and sub_type in ("human", "motion", ""):
                job_type = "motion_human"

        job_payload: dict[str, Any] = dict(payload)
        if parsed_wh.event_id:
            job_payload["event_id"] = parsed_wh.event_id
        elif req_id:
            job_payload["request_id"] = req_id
        if parsed_wh.timestamp_ms is not None:
            job_payload.setdefault("timestamp", parsed_wh.timestamp_ms)
            job_payload.setdefault("start_timestamp_ms", parsed_wh.timestamp_ms)
        if parsed_wh.end_timestamp_ms is not None:
            job_payload.setdefault("end_timestamp_ms", parsed_wh.end_timestamp_ms)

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
                    payload=job_payload,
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
                        payload=job_payload,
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

        dashboard_url = ""
        is_local_env = os.environ.get("HEARTHGUARD_ENV", "local").strip().lower() in {
            "",
            "local",
            "dev",
            "development",
            "test",
        }
        is_localhost_url = web_base.startswith(("http://localhost", "http://127.0.0.1"))
        if web_base.startswith(("https://", "http://")) and (is_local_env or not is_localhost_url):
            issued_link_tok = await tenant_tokens.issue_token(
                home_id=matched_acct.home_id,
                org_id=matched_acct.org_id,
                role="family_admin",
                label="Ring Linked Family Passkey",
                ttl_days=90,
            )
            dashboard_url = f"{web_base.rstrip('/')}/dashboard#token={issued_link_tok.raw_token}"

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
                    "dashboard_url": dashboard_url,
                },
                headers={"Cache-Control": "no-store"},
            )

        home_url = f"{api_base.rstrip('/')}/auth/ring/home"
        html_doc = _render_ring_link_html(
            home_id=matched_acct.home_id,
            camera_names=[str(c.get("name") or c.get("device_id") or "") for c in synced],
            home_url=home_url,
            completed=True,
            dashboard_url=dashboard_url,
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
                    row.home_id = tok.home_id
                    row.ring_account_id = ring_account_id
                    row.provider = "ring_partner"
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
                stale_drill = await session.get(CameraLiveFrameRow, cam.device_id)
                if stale_drill is not None and stale_drill.source_kind.startswith("drill:"):
                    await session.delete(stale_drill)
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
            rows = list(
                (
                    await session.execute(select(CameraRow).where(CameraRow.home_id == home_id))
                ).scalars()
            )
        has_real_ring = any(r.provider == "ring_partner" for r in rows)
        visible_rows = [r for r in rows if r.provider == "ring_partner"] if has_real_ring else rows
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
                for r in visible_rows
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
                        .limit(90)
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
                    "narrative_text": json.loads(r.metrics_json).get("narrative"),
                    "metrics": json.loads(r.metrics_json),
                    "delivered_channels": json.loads(r.delivered_channels_json),
                    "sent_at_ms": r.sent_at_ms,
                    "notified_at_ms": r.notified_at_ms,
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
                    "frame_count": len(json.loads(r.blurred_frames_json or "[]")),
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
        incident = await _ingest_telemetry_event(event)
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
            "frame_metadata": view.frame_metadata,
            "detection_summary": view.detection_summary,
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
        await _clear_camera_incident_if_none_open(updated.home_id, updated.camera_id)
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

    # --- Session Auto-Discovery, Home Management & Live Ingestion Inspector ---

    @app.get("/v1/auth/session")
    async def get_auth_session(
        principal: TenantPrincipal = Depends(require_session_principal),
    ) -> dict[str, Any]:
        """Validate bearer passkey/admin key and return accessible homes (zero manual Home ID needed)."""
        await _ensure_schema()
        async with active_db.session() as session:
            if principal.role == "super_admin":
                homes = list(
                    (
                        await session.execute(
                            select(HomeRow).order_by(HomeRow.updated_at_ms.desc())
                        )
                    ).scalars()
                )
            elif principal.role == "org_admin" and principal.org_id:
                homes = list(
                    (
                        await session.execute(
                            select(HomeRow)
                            .where(HomeRow.org_id == principal.org_id)
                            .order_by(HomeRow.updated_at_ms.desc())
                        )
                    ).scalars()
                )
            elif principal.home_id:
                h_row = await session.get(HomeRow, principal.home_id)
                if h_row is None:
                    now_ms = active_clock.now_ms()
                    async with active_db.session() as w_sess, w_sess.begin():
                        if await w_sess.get(HomeRow, principal.home_id) is None:
                            w_sess.add(
                                HomeRow(
                                    home_id=principal.home_id,
                                    org_id=principal.org_id or "family_default",
                                    display_name=principal.home_id,
                                    created_at_ms=now_ms,
                                    updated_at_ms=now_ms,
                                )
                            )
                    h_row = await session.get(HomeRow, principal.home_id)
                homes = [h_row] if h_row is not None else []
            else:
                homes = []

            home_summaries: list[dict[str, Any]] = []
            for h in homes:
                cam_count = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(CameraRow)
                            .where(CameraRow.home_id == h.home_id)
                        )
                    ).scalar_one()
                )
                ring_count = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(RingAccountRow)
                            .where(
                                RingAccountRow.home_id == h.home_id,
                                RingAccountRow.auth_status == "ACTIVE",
                            )
                        )
                    ).scalar_one()
                )
                open_incidents = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(IncidentRow)
                            .where(
                                IncidentRow.home_id == h.home_id,
                                IncidentRow.status == "OPEN",
                            )
                        )
                    ).scalar_one()
                )
                st = await session.get(HomeStateRow, h.home_id)
                home_summaries.append(
                    {
                        "home_id": h.home_id,
                        "org_id": h.org_id,
                        "display_name": h.display_name,
                        "timezone": h.timezone,
                        "camera_count": cam_count,
                        "ring_linked": ring_count > 0,
                        "open_incident_count": open_incidents,
                        "occupancy_state": st.occupancy_state
                        if st is not None
                        else "HOME_OCCUPIED",
                    }
                )

        return {
            "principal": {
                "role": principal.role,
                "org_id": principal.org_id,
                "home_id": principal.home_id,
                "label": principal.label,
                "email": principal.email,
                "auth_provider": principal.auth_provider,
                "can_write": principal.role in ("super_admin", "org_admin", "family_admin"),
                "is_platform_owner": oauth_service.is_platform_owner(principal),
            },
            "homes": home_summaries,
        }

    # --- Google & Apple OIDC Sign-In (Existing Users Matched by Verified Email) ---

    @app.get("/v1/auth/oauth/providers")
    async def get_oauth_providers() -> dict[str, Any]:
        """Return public non-secret status of Google and Apple Sign-In providers."""
        return oauth_service.provider_status()

    @app.post("/v1/auth/oauth/{provider}/start")
    async def start_oauth_signin(
        provider: OAuthProvider,
        body: OAuthStartRequest,
    ) -> dict[str, Any]:
        """Start Google or Apple OAuth authorization code flow with signed anti-CSRF state."""
        try:
            res = oauth_service.start_authorization(
                provider=provider,
                redirect_uri=body.redirect_uri,
                next_path=body.next_path,
            )
        except OAuthAuthError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        return {
            "provider": res.provider,
            "authorization_url": res.authorization_url,
            "state": res.state,
        }

    @app.post("/v1/auth/oauth/{provider}/callback")
    async def handle_oauth_callback(
        provider: OAuthProvider,
        body: OAuthCallbackRequest,
    ) -> dict[str, Any]:
        """Exchange provider code, cryptographically verify ID token, and match an existing user."""
        await _ensure_schema()
        try:
            res = await oauth_service.complete_callback(
                provider=provider,
                code=body.code,
                state=body.state,
                redirect_uri=body.redirect_uri,
                user_json=body.user_json,
            )
        except OAuthAuthError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        return {
            "handoff_code": res.handoff_code,
            "next_path": res.next_path,
            "provider": res.provider,
            "user": res.user,
        }

    @app.post("/v1/auth/oauth/complete")
    async def complete_oauth_handoff(
        body: OAuthCompleteRequest,
    ) -> dict[str, Any]:
        """Redeem a single-use 90-second OAuth handoff code for a HearthGuard session token."""
        await _ensure_schema()
        try:
            res = await oauth_service.redeem_handoff_code(body.code)
        except OAuthAuthError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        return {
            "access_token": res.access_token,
            "provider": res.provider,
            "user": res.user,
            "expires_at_ms": res.expires_at_ms,
        }

    @app.post("/v1/auth/oauth/exchange")
    async def exchange_oauth_id_token(
        body: OAuthIdTokenExchangeRequest,
    ) -> dict[str, Any]:
        """Verify a Google or Apple ID token directly and issue a HearthGuard session token."""
        await _ensure_schema()
        try:
            res = await oauth_service.exchange_id_token(
                provider=body.provider,
                id_token=body.id_token,
            )
        except OAuthAuthError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
        return {
            "access_token": res.access_token,
            "provider": res.provider,
            "user": res.user,
            "expires_at_ms": res.expires_at_ms,
        }

    # --- Authorized Family & Admin Sign-In User Management ---

    @app.get("/v1/homes/{home_id}/users")
    async def list_home_users(
        home_id: str,
        _principal: TenantPrincipal = Depends(require_home_read),
    ) -> dict[str, Any]:
        """List email accounts authorized to sign in to this home via Google or Apple."""
        await _ensure_schema()
        rows = await oauth_service.list_home_users(home_id)
        return {"home_id": home_id, "users": [serialize_user_row(r) for r in rows]}

    @app.post("/v1/homes/{home_id}/users", status_code=status.HTTP_201_CREATED)
    async def upsert_home_user(
        home_id: str,
        body: HomeUserUpsertRequest,
        principal: TenantPrincipal = Depends(require_home_write),
    ) -> dict[str, Any]:
        """Authorize a family member's Google/Apple email for this home (no public self-signup)."""
        await _ensure_schema()
        from hearthguard_backend.oauth_auth import normalize_email
        from hearthguard_core.db.models import UserAccountRow

        try:
            clean_email = normalize_email(body.email)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Please enter a valid email address.",
            ) from exc

        async with active_db.session() as session:
            existing = (
                await session.execute(
                    select(UserAccountRow).where(UserAccountRow.email == clean_email)
                )
            ).scalar_one_or_none()
            if (
                existing is not None
                and principal.role != "super_admin"
                and (
                    existing.role in ("super_admin", "org_admin")
                    or (existing.home_id is not None and existing.home_id != home_id)
                )
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This email belongs to a higher-privilege or different-home account.",
                )

        row = await oauth_service.upsert_user(
            email=clean_email,
            display_name=body.display_name,
            role=body.role,
            home_id=home_id,
            enabled=body.enabled,
        )
        return {"user": serialize_user_row(row)}

    @app.delete("/v1/homes/{home_id}/users/{user_id}")
    async def delete_home_user(
        home_id: str,
        user_id: str,
        _principal: TenantPrincipal = Depends(require_home_write),
    ) -> dict[str, Any]:
        """Remove an authorized family sign-in email from this home."""
        await _ensure_schema()
        deleted = await oauth_service.delete_user(user_id, home_id=home_id)
        if not deleted:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        return {"deleted": True, "user_id": user_id}

    @app.get("/v1/admin/users")
    async def list_all_users(
        _principal: TenantPrincipal = Depends(require_super_admin_principal),
    ) -> dict[str, Any]:
        """List all authorized Google/Apple user accounts across all homes (super_admin)."""
        await _ensure_schema()
        rows = await oauth_service.list_all_users()
        return {"users": [serialize_user_row(r) for r in rows]}

    @app.post("/v1/admin/users", status_code=status.HTTP_201_CREATED)
    async def admin_upsert_user(
        body: AdminUserUpsertRequest,
        _principal: TenantPrincipal = Depends(require_super_admin_principal),
    ) -> dict[str, Any]:
        """Create or update any authorized user account (including super_admin / org_admin)."""
        await _ensure_schema()
        try:
            row = await oauth_service.upsert_user(
                email=body.email,
                display_name=body.display_name,
                role=body.role,
                home_id=body.home_id,
                org_id=body.org_id,
                enabled=body.enabled,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        return {"user": serialize_user_row(row)}

    @app.delete("/v1/admin/users/{user_id}")
    async def admin_delete_user(
        user_id: str,
        _principal: TenantPrincipal = Depends(require_super_admin_principal),
    ) -> dict[str, Any]:
        """Delete any authorized user account (super_admin)."""
        await _ensure_schema()
        deleted = await oauth_service.delete_user(user_id)
        if not deleted:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        return {"deleted": True, "user_id": user_id}

    # --- Platform Owner System-Wide Video Reprocessing & Re-Summarization ---

    @app.get("/v1/admin/reprocess/overview")
    async def admin_reprocess_overview(
        _principal: TenantPrincipal = Depends(require_platform_owner_principal),
    ) -> dict[str, Any]:
        """Platform-wide pipeline version status, worker health, queue depth, and home eligibility."""
        await _ensure_schema()
        return await reprocess_service.get_overview()

    @app.get("/v1/admin/reprocess/runs")
    async def admin_list_reprocess_runs(
        limit: int = Query(default=25, ge=1, le=100),
        _principal: TenantPrincipal = Depends(require_platform_owner_principal),
    ) -> dict[str, Any]:
        """List recent system-wide reprocessing runs (owner-only)."""
        await _ensure_schema()
        runs = await reprocess_service.list_runs(limit=limit)
        return {"runs": runs}

    @app.post("/v1/admin/reprocess/runs", status_code=status.HTTP_202_ACCEPTED)
    async def admin_create_reprocess_run(
        body: ReprocessRunCreateRequest,
        principal: TenantPrincipal = Depends(require_platform_owner_principal),
    ) -> dict[str, Any]:
        """Launch a Dry-Run Diff or Direct Commit reprocessing run across homes and dates."""
        await _ensure_schema()
        try:
            run = await reprocess_service.create_run(
                initiated_by_email=principal.email or principal.label,
                mode=body.mode,
                apply_mode=body.apply_mode,
                date_start=body.date_start,
                date_end=body.date_end,
                home_ids=body.home_ids,
                respect_vlm_opt_in=body.respect_vlm_opt_in,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        return {"run": run}

    @app.get("/v1/admin/reprocess/runs/{run_id}")
    async def admin_get_reprocess_run(
        run_id: str,
        _principal: TenantPrincipal = Depends(require_platform_owner_principal),
    ) -> dict[str, Any]:
        """Fetch live progress and per-home before/after diffs for a reprocessing run."""
        await _ensure_schema()
        detail = await reprocess_service.get_run_detail(run_id)
        if detail is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Reprocess run not found"
            )
        return {"run": detail}

    @app.post("/v1/admin/reprocess/runs/{run_id}/promote")
    async def admin_promote_reprocess_run(
        run_id: str,
        _principal: TenantPrincipal = Depends(require_platform_owner_principal),
    ) -> dict[str, Any]:
        """Atomically promote a completed Dry-Run into live tables (silent, zero notifications)."""
        await _ensure_schema()
        try:
            detail = await reprocess_service.promote_run(run_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Reprocess run not found"
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        return {"run": detail}

    @app.post("/v1/admin/reprocess/runs/{run_id}/cancel")
    async def admin_cancel_reprocess_run(
        run_id: str,
        _principal: TenantPrincipal = Depends(require_platform_owner_principal),
    ) -> dict[str, Any]:
        """Cooperatively cancel a queued or running reprocessing run."""
        await _ensure_schema()
        try:
            detail = await reprocess_service.cancel_run(run_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Reprocess run not found"
            ) from exc
        return {"run": detail}

    @app.post("/v1/homes", status_code=status.HTTP_201_CREATED)
    async def create_home(
        body: HomeCreateRequest,
        principal: TenantPrincipal = Depends(require_session_principal),
    ) -> dict[str, Any]:
        """Provision a new home record for super_admin or matching org_admin."""
        await _ensure_schema()
        if principal.role not in ("super_admin", "org_admin"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only platform or organization admins can create new homes",
            )
        target_org = principal.org_id if principal.role == "org_admin" else body.org_id
        assert target_org is not None
        slug = "".join(ch if ch.isalnum() else "_" for ch in body.display_name.lower()).strip("_")[
            :24
        ]
        hid = (body.home_id or "").strip() or f"home_{slug or 'main'}_{uuid4().hex[:6]}"
        now_ms = active_clock.now_ms()
        async with active_db.session() as session, session.begin():
            existing = await session.get(HomeRow, hid)
            if existing is None:
                session.add(
                    HomeRow(
                        home_id=hid,
                        org_id=target_org,
                        display_name=body.display_name.strip(),
                        timezone=body.timezone.strip(),
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                )
            else:
                existing.display_name = body.display_name.strip()
                existing.timezone = body.timezone.strip()
                existing.updated_at_ms = now_ms
        return {
            "home_id": hid,
            "org_id": target_org,
            "display_name": body.display_name.strip(),
            "timezone": body.timezone.strip(),
        }

    @app.put("/v1/homes/{home_id}", dependencies=[Depends(require_home_write)])
    async def update_home_settings(home_id: str, body: HomeUpdateRequest) -> dict[str, Any]:
        await _ensure_schema()
        now_ms = active_clock.now_ms()
        async with active_db.session() as session, session.begin():
            home = await session.get(HomeRow, home_id)
            if home is None:
                home = HomeRow(
                    home_id=home_id,
                    display_name=body.display_name.strip(),
                    timezone=body.timezone.strip(),
                    created_at_ms=now_ms,
                    updated_at_ms=now_ms,
                )
                session.add(home)
            else:
                home.display_name = body.display_name.strip()
                home.timezone = body.timezone.strip()
                home.updated_at_ms = now_ms
        return {
            "home_id": home_id,
            "display_name": body.display_name.strip(),
            "timezone": body.timezone.strip(),
        }

    @app.post("/v1/homes/{home_id}/ring/oauth-start", dependencies=[Depends(require_home_write)])
    async def home_ring_oauth_start(home_id: str) -> dict[str, str]:
        """Start Partner-initiated Ring OAuth PKCE S256 linking scoped to `home_id`."""
        await _ensure_schema()
        now_ms = active_clock.now_ms()
        _prune_expired_oauth_states(now_ms)
        async with active_db.session() as session:
            home = await session.get(HomeRow, home_id)
        org_id = home.org_id if home is not None else "family_default"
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

    @app.post("/v1/homes/{home_id}/ring/sync", dependencies=[Depends(require_home_write)])
    async def sync_home_ring_devices(home_id: str) -> dict[str, Any]:
        """Re-sync all active Ring accounts linked to `home_id` and queue initial snapshot probes."""
        await _ensure_schema()
        async with active_db.session() as session:
            accts = list(
                (
                    await session.execute(
                        select(RingAccountRow).where(RingAccountRow.home_id == home_id)
                    )
                ).scalars()
            )
        if not accts:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No Ring account is linked to this home yet. Link via the Ring app or OAuth.",
            )
        all_cams: list[dict[str, Any]] = []
        for acct in accts:
            synced = await _sync_account_devices(acct.ring_account_id)
            all_cams.extend(synced)

        # Trigger immediate initial snapshot probe for online synced cameras lacking a real live frame
        now_ms = active_clock.now_ms()
        probe_job_ids: list[str] = []
        async with active_db.session() as session, session.begin():
            for cam_dict in all_cams:
                dev_id = str(cam_dict.get("device_id") or "")
                if not dev_id or str(cam_dict.get("online_status") or "online") == "offline":
                    continue
                existing_lf = await session.get(CameraLiveFrameRow, dev_id)
                if existing_lf is None or existing_lf.expires_at_ms < now_ms:
                    jid = await queue.enqueue_job(
                        session,
                        home_id=home_id,
                        camera_id=dev_id,
                        job_type="snapshot_watch",
                        payload={"requested_by": "dashboard_probe"},
                        now_ms=now_ms,
                    )
                    probe_job_ids.append(jid)
        for jid in probe_job_ids[:4]:
            with contextlib.suppress(Exception):
                await _await_or_execute_job(jid)

        return {
            "home_id": home_id,
            "accounts_synced": len(accts),
            "camera_count": len(all_cams),
            "cameras": all_cams,
        }

    @app.get("/v1/homes/{home_id}/ingestion", dependencies=[Depends(require_home_read)])
    async def get_home_live_ingestion(home_id: str, response: Response) -> dict[str, Any]:
        """Return real-time ingestion queue, Ring link status, worker health, live frames & telemetry."""
        await _ensure_schema()
        response.headers["Cache-Control"] = "no-store"
        now_ms = active_clock.now_ms()

        async with active_db.session() as session:
            home = await session.get(HomeRow, home_id)
            st = await session.get(HomeStateRow, home_id)
            cam_rows = list(
                (
                    await session.execute(
                        select(CameraRow)
                        .where(CameraRow.home_id == home_id)
                        .order_by(CameraRow.room_name.asc())
                    )
                ).scalars()
            )
            cam_ids = [c.camera_id for c in cam_rows]
            real_ring_cam_ids = {c.camera_id for c in cam_rows if c.provider == "ring_partner"}

            ring_rows = list(
                (
                    await session.execute(
                        select(RingAccountRow)
                        .where(RingAccountRow.home_id == home_id)
                        .order_by(RingAccountRow.updated_at_ms.desc())
                    )
                ).scalars()
            )

            status_counts_raw = (
                await session.execute(
                    select(VisionJobRow.status, func.count())
                    .where(VisionJobRow.home_id == home_id)
                    .group_by(VisionJobRow.status)
                )
            ).all()
            queue_counts: dict[str, int] = {"PENDING": 0, "PROCESSING": 0, "DONE": 0, "FAILED": 0}
            for st_name, cnt in status_counts_raw:
                queue_counts[str(st_name)] = int(cnt)

            recent_jobs = list(
                (
                    await session.execute(
                        select(VisionJobRow)
                        .where(VisionJobRow.home_id == home_id)
                        .order_by(VisionJobRow.created_at_ms.desc())
                        .limit(25)
                    )
                ).scalars()
            )

            recent_webhooks: list[WebhookDedupeRow] = []
            if cam_ids:
                recent_webhooks = list(
                    (
                        await session.execute(
                            select(WebhookDedupeRow)
                            .where(WebhookDedupeRow.camera_id.in_(cam_ids))
                            .order_by(WebhookDedupeRow.received_at_ms.desc())
                            .limit(20)
                        )
                    ).scalars()
                )

            live_frames = list(
                (
                    await session.execute(
                        select(CameraLiveFrameRow).where(
                            CameraLiveFrameRow.home_id == home_id,
                            CameraLiveFrameRow.expires_at_ms >= now_ms,
                        )
                    )
                ).scalars()
            )

            recent_tel = list(
                (
                    await session.execute(
                        select(TelemetryEventRow)
                        .where(TelemetryEventRow.home_id == home_id)
                        .order_by(TelemetryEventRow.timestamp_ms.desc())
                        .limit(30)
                    )
                ).scalars()
            )

            recent_chunks = list(
                (
                    await session.execute(
                        select(AnalyzedMediaChunkRow)
                        .where(AnalyzedMediaChunkRow.home_id == home_id)
                        .order_by(AnalyzedMediaChunkRow.created_at_ms.desc())
                        .limit(30)
                    )
                ).scalars()
            )
            chunk_counts_raw = (
                await session.execute(
                    select(AnalyzedMediaChunkRow.status, func.count())
                    .where(AnalyzedMediaChunkRow.home_id == home_id)
                    .group_by(AnalyzedMediaChunkRow.status)
                )
            ).all()
            analyzed_chunk_counts: dict[str, int] = {
                "ANALYZED": 0,
                "ANALYZING": 0,
                "NO_MEDIA": 0,
                "FAILED": 0,
            }
            for ch_status, ch_cnt in chunk_counts_raw:
                analyzed_chunk_counts[str(ch_status)] = int(ch_cnt)

            heartbeats = list((await session.execute(select(DeadManHeartbeatRow))).scalars())
            open_incident_cams = set(
                (
                    await session.execute(
                        select(IncidentRow.camera_id).where(
                            IncidentRow.home_id == home_id,
                            IncidentRow.status == "OPEN",
                        )
                    )
                ).scalars()
            )

        hb_by_name = {hb.service_name: hb for hb in heartbeats}

        def _worker_summary(name: str) -> dict[str, Any]:
            hb = hb_by_name.get(name)
            if hb is None:
                return {
                    "service_name": name,
                    "online": False,
                    "last_heartbeat_ms": None,
                    "age_sec": None,
                    "details": {},
                }
            details = _parse_heartbeat_details(hb.details_json)
            if hb.last_heartbeat_ms <= 0:
                return {
                    "service_name": name,
                    "online": False,
                    "last_heartbeat_ms": None,
                    "age_sec": None,
                    "details": details,
                }
            age_sec = max(0.0, round((now_ms - hb.last_heartbeat_ms) / 1000.0, 1))
            cipher_ok = details.get("token_cipher_ok") is not False
            return {
                "service_name": name,
                "online": age_sec <= 90.0 and cipher_ok,
                "last_heartbeat_ms": hb.last_heartbeat_ms,
                "age_sec": age_sec,
                "details": details,
            }

        frames_by_cam = {
            f.camera_id: {
                "camera_id": f.camera_id,
                "camera_state": (
                    "ACTIVE"
                    if (f.camera_state == "INCIDENT" and f.camera_id not in open_incident_cams)
                    else f.camera_state
                ),
                "person_count": f.person_count,
                "inference_ms": f.inference_ms,
                "source_kind": f.source_kind,
                "overlay_jpeg_b64": f.overlay_jpeg_b64,
                "updated_at_ms": f.updated_at_ms,
            }
            for f in live_frames
            if not (f.camera_id in real_ring_cam_ids and f.source_kind.startswith("drill:"))
        }
        # Merge any in-memory debug_hub frame if newer
        for cid in cam_ids:
            mem_frame = debug_hub.get(cid)
            existing_f = frames_by_cam.get(cid)
            prev_updated_ms = (
                existing_f["updated_at_ms"]
                if existing_f is not None and isinstance(existing_f["updated_at_ms"], int)
                else 0
            )
            if mem_frame is not None and (
                existing_f is None or mem_frame.timestamp_ms > prev_updated_ms
            ):
                frames_by_cam[cid] = {
                    "camera_id": cid,
                    "camera_state": mem_frame.camera_state,
                    "person_count": mem_frame.person_count,
                    "inference_ms": round(mem_frame.inference_ms, 2),
                    "source_kind": "debug_push",
                    "overlay_jpeg_b64": base64.b64encode(mem_frame.jpeg_bytes).decode("ascii"),
                    "updated_at_ms": mem_frame.timestamp_ms,
                }

        return {
            "home_id": home_id,
            "display_name": home.display_name if home is not None else home_id,
            "last_webhook_received_ms": st.last_webhook_received_ms if st is not None else None,
            "ring_accounts": [
                {
                    "ring_account_id": r.ring_account_id,
                    "linking_mode": r.linking_mode,
                    "auth_status": r.auth_status,
                    "token_version": r.token_version,
                    "expires_at_ms": r.expires_at_ms,
                    "last_refresh_at_ms": r.last_refresh_at_ms,
                    "last_error": r.last_error,
                }
                for r in ring_rows
            ],
            "worker_health": {
                "vision": _worker_summary("hearthguard-vision"),
                "backend": _worker_summary("hearthguard-backend"),
            },
            "queue_counts": queue_counts,
            "analyzed_chunk_counts": analyzed_chunk_counts,
            "recent_analyzed_chunks": [
                {
                    "chunk_id": ch.chunk_id,
                    "camera_id": ch.camera_id,
                    "job_id": ch.job_id,
                    "external_chunk_key": ch.external_chunk_key,
                    "source_kind": ch.source_kind,
                    "status": ch.status,
                    "chunk_started_at_ms": ch.chunk_started_at_ms,
                    "chunk_ended_at_ms": ch.chunk_ended_at_ms,
                    "frames_analyzed": ch.frames_analyzed,
                    "frames_with_person": ch.frames_with_person,
                    "persons_detected_max": ch.persons_detected_max,
                    "avg_inference_ms": ch.avg_inference_ms,
                    "final_camera_state": ch.final_camera_state,
                    "incident_triggered": ch.incident_triggered,
                    "detection_summary": ch.detection_summary,
                    "events": json.loads(ch.events_json or "[]"),
                    "error_message": ch.error_message,
                    "created_at_ms": ch.created_at_ms,
                    "analyzed_at_ms": ch.analyzed_at_ms,
                }
                for ch in recent_chunks
            ],
            "recent_jobs": [
                {
                    "job_id": j.job_id,
                    "camera_id": j.camera_id,
                    "job_type": j.job_type,
                    "status": j.status,
                    "attempts": j.attempts,
                    "locked_by": j.locked_by,
                    "last_error": j.last_error,
                    "created_at_ms": j.created_at_ms,
                    "completed_at_ms": j.completed_at_ms,
                    "duration_ms": (
                        j.completed_at_ms - (j.locked_at_ms or j.created_at_ms)
                        if j.completed_at_ms is not None
                        else None
                    ),
                }
                for j in recent_jobs
            ],
            "recent_webhooks": [
                {
                    "request_id": w.request_id,
                    "provider": w.provider,
                    "event_type": w.event_type,
                    "camera_id": w.camera_id,
                    "received_at_ms": w.received_at_ms,
                }
                for w in recent_webhooks
            ],
            "live_frames": list(frames_by_cam.values()),
            "recent_telemetry": [
                {
                    "event_id": t.event_id,
                    "camera_id": t.camera_id,
                    "room_name": t.room_name,
                    "event_type": t.event_type,
                    "camera_state": t.camera_state,
                    "down_tier": t.down_tier,
                    "timestamp_ms": t.timestamp_ms,
                }
                for t in recent_tel
            ],
        }

    @app.get("/v1/homes/{home_id}/analyzed-chunks", dependencies=[Depends(require_home_read)])
    async def list_home_analyzed_chunks(
        home_id: str,
        limit: int = Query(default=40, ge=1, le=200),
        camera_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        """Return durable ledger of analyzed video chunks/clips for `home_id`."""
        await _ensure_schema()
        async with active_db.session() as session:
            stmt = select(AnalyzedMediaChunkRow).where(AnalyzedMediaChunkRow.home_id == home_id)
            if camera_id:
                stmt = stmt.where(AnalyzedMediaChunkRow.camera_id == camera_id)
            rows = list(
                (
                    await session.execute(
                        stmt.order_by(AnalyzedMediaChunkRow.created_at_ms.desc()).limit(limit)
                    )
                ).scalars()
            )
        return {
            "home_id": home_id,
            "chunks": [
                {
                    "chunk_id": ch.chunk_id,
                    "camera_id": ch.camera_id,
                    "job_id": ch.job_id,
                    "external_chunk_key": ch.external_chunk_key,
                    "source_kind": ch.source_kind,
                    "status": ch.status,
                    "chunk_started_at_ms": ch.chunk_started_at_ms,
                    "chunk_ended_at_ms": ch.chunk_ended_at_ms,
                    "frames_analyzed": ch.frames_analyzed,
                    "frames_with_person": ch.frames_with_person,
                    "persons_detected_max": ch.persons_detected_max,
                    "avg_inference_ms": ch.avg_inference_ms,
                    "final_camera_state": ch.final_camera_state,
                    "incident_triggered": ch.incident_triggered,
                    "detection_summary": ch.detection_summary,
                    "events": json.loads(ch.events_json or "[]"),
                    "error_message": ch.error_message,
                    "created_at_ms": ch.created_at_ms,
                    "analyzed_at_ms": ch.analyzed_at_ms,
                }
                for ch in rows
            ],
        }

    @app.post("/v1/homes/{home_id}/cameras/scan-clips", dependencies=[Depends(require_home_write)])
    async def scan_home_ring_clips(home_id: str) -> dict[str, Any]:
        """Poll Ring history for new unanalyzed video clips, analyze them, and mark them ANALYZED."""
        await _ensure_schema()
        rt = _get_embedded_vision()
        new_job_ids: list[str] = await rt.poll_ring_history_once(
            home_id=home_id,
            lookback_ms=3_600_000,
        )
        outcomes: list[dict[str, Any]] = []
        for jid in new_job_ids[:10]:
            outcome = await _await_or_execute_job(jid)
            outcomes.append(outcome)
        return {
            "home_id": home_id,
            "new_clips_found": len(new_job_ids),
            "processed_jobs": outcomes,
        }

    @app.post(
        "/v1/homes/{home_id}/cameras/register",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_home_write)],
    )
    async def register_home_camera(home_id: str, body: CameraRegisterRequest) -> dict[str, Any]:
        """Register a non-Ring LAN RTSP / ONVIF or Local Edge Bridge camera (ADR-005 vendor-agnostic)."""
        await _ensure_schema()
        now_ms = active_clock.now_ms()
        decision = await billing_service.check_home_entitlement(home_id)
        async with active_db.session() as session, session.begin():
            home = await session.get(HomeRow, home_id)
            if home is None:
                home = HomeRow(
                    home_id=home_id,
                    display_name=home_id,
                    created_at_ms=now_ms,
                    updated_at_ms=now_ms,
                )
                session.add(home)
                await session.flush()

            existing_count = int(
                (
                    await session.execute(
                        select(func.count())
                        .select_from(CameraRow)
                        .where(CameraRow.home_id == home_id)
                    )
                ).scalar_one()
            )
            slug = "".join(ch if ch.isalnum() else "_" for ch in body.room_name.lower()).strip("_")[
                :24
            ]
            cam_id = (
                body.camera_id or ""
            ).strip() or f"cam_{body.provider}_{slug or 'room'}_{uuid4().hex[:6]}"
            existing = await session.get(CameraRow, cam_id)
            if existing is None:
                if existing_count >= decision.max_cameras:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail=f"Camera limit reached ({decision.max_cameras} cameras max for current plan).",
                    )
                cam = CameraRow(
                    camera_id=cam_id,
                    home_id=home_id,
                    org_id=home.org_id,
                    room_name=body.room_name.strip(),
                    provider=body.provider,
                    power_source=body.power_source,
                    online_status="online",
                    has_active_plan=True,
                    motion_events_enabled=True,
                    recording_access_enabled=True,
                    last_seen_at_ms=now_ms,
                    created_at_ms=now_ms,
                    updated_at_ms=now_ms,
                )
                session.add(cam)
            else:
                if existing.home_id != home_id:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Camera ID belongs to another home",
                    )
                existing.room_name = body.room_name.strip()
                existing.provider = body.provider
                existing.power_source = body.power_source
                existing.updated_at_ms = now_ms

        return {
            "camera_id": cam_id,
            "home_id": home_id,
            "room_name": body.room_name.strip(),
            "provider": body.provider,
            "power_source": body.power_source,
            "online_status": "online",
            "video_only_enforced": True,
        }

    async def _await_or_execute_job(job_id: str) -> dict[str, Any]:
        """Give dedicated vision worker up to 1.8s to complete `job_id`, else run embedded fallback."""
        now_ms = active_clock.now_ms()
        async with active_db.session() as session:
            vis_hb = await session.get(DeadManHeartbeatRow, "hearthguard-vision")
        vision_online = _is_vision_heartbeat_ready(vis_hb, now_ms=now_ms, max_age_ms=45_000)

        if vision_online:
            for _ in range(6):
                await asyncio.sleep(0.3)
                async with active_db.session() as session:
                    j_check = await session.get(VisionJobRow, job_id)
                if j_check is not None and j_check.status in ("DONE", "FAILED"):
                    return {
                        "job_id": j_check.job_id,
                        "status": j_check.status,
                        "locked_by": j_check.locked_by,
                        "last_error": j_check.last_error,
                    }

        rt = _get_embedded_vision()
        while True:
            async with active_db.session() as session:
                j_row = await session.get(VisionJobRow, job_id)
            if j_row is None or j_row.status != "PENDING":
                break
            await rt.process_one_job()

        async with active_db.session() as session:
            final_job = await session.get(VisionJobRow, job_id)
        return {
            "job_id": job_id,
            "status": final_job.status if final_job is not None else "UNKNOWN",
            "locked_by": final_job.locked_by if final_job is not None else None,
            "last_error": final_job.last_error if final_job is not None else None,
        }

    @app.post(
        "/v1/homes/{home_id}/cameras/{camera_id}/probe",
        dependencies=[Depends(require_home_write)],
    )
    async def probe_home_camera_now(home_id: str, camera_id: str) -> dict[str, Any]:
        """Trigger an immediate video-only snapshot probe & pose overlay update for `camera_id`."""
        await _ensure_schema()
        now_ms = active_clock.now_ms()
        async with active_db.session() as session, session.begin():
            cam = await session.get(CameraRow, camera_id)
            if cam is None or cam.home_id != home_id:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found in home"
                )
            existing_lf = await session.get(CameraLiveFrameRow, camera_id)
            if (
                cam.provider == "ring_partner"
                and existing_lf is not None
                and existing_lf.source_kind.startswith("drill:")
            ):
                await session.delete(existing_lf)
            job_id = await queue.enqueue_job(
                session,
                home_id=home_id,
                camera_id=camera_id,
                job_type="snapshot_watch",
                payload={"requested_by": "dashboard_probe"},
                now_ms=now_ms,
            )

        outcome = await _await_or_execute_job(job_id)
        async with active_db.session() as session:
            lf = await session.get(CameraLiveFrameRow, camera_id)
        has_real_lf = lf is not None and not lf.source_kind.startswith("drill:")
        return {
            **outcome,
            "camera_id": camera_id,
            "has_live_frame": has_real_lf,
            "live_frame": (
                {
                    "camera_id": lf.camera_id,
                    "camera_state": lf.camera_state,
                    "person_count": lf.person_count,
                    "inference_ms": lf.inference_ms,
                    "source_kind": lf.source_kind,
                    "overlay_jpeg_b64": lf.overlay_jpeg_b64,
                    "updated_at_ms": lf.updated_at_ms,
                }
                if (lf is not None and has_real_lf)
                else None
            ),
        }

    @app.post(
        "/v1/homes/{home_id}/cameras/{camera_id}/whep",
        dependencies=[Depends(require_home_write)],
    )
    async def start_camera_whep_stream(
        home_id: str, camera_id: str, body: WhepOfferRequest
    ) -> dict[str, str]:
        """Start a strictly video-only WebRTC WHEP live stream (CA Penal Code §632 enforced)."""
        await _ensure_schema()
        try:
            assert_sdp_video_only(body.offer_sdp)
        except VideoOnlyViolationError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        async with active_db.session() as session:
            cam = await session.get(CameraRow, camera_id)
        if cam is None or cam.home_id != home_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found in home"
            )
        if not cam.ring_account_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Camera is not linked to an active Ring account",
            )
        comp_ids = json.loads(cam.component_ids_json) if cam.component_ids_json else []
        comp_id = str(comp_ids[0]) if len(comp_ids) > 1 else None

        try:
            tok = await refresher.read_access_token(cam.ring_account_id)
        except TokenCryptoError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "Cannot decrypt Ring OAuth token on backend (HEARTHGUARD_TOKEN_ENCRYPTION_KEYS "
                    "mismatch or missing). Re-link your Ring account or restore the encryption key."
                ),
            ) from exc
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Linked Ring account record not found; please re-link your Ring account.",
            ) from exc

        access_token = tok.access_token
        token_version = tok.token_version
        if tok.expires_at_ms <= active_clock.now_ms() + 60_000 and _has_real_ring_oauth_creds(
            active_auth_config
        ):
            proactive = await refresher.refresh_account_locked(
                cam.ring_account_id,
                force=False,
                expected_version=tok.token_version,
            )
            if (
                proactive.status in (RefreshStatus.ROTATED, RefreshStatus.ALREADY_ROTATED)
                and proactive.access_token
            ):
                access_token = proactive.access_token
                token_version = proactive.token_version

        try:
            sess = await active_ring_client.create_whep_session(
                access_token,
                camera_id,
                offer_sdp=body.offer_sdp,
                component_id=comp_id,
            )
        except RingUnauthorizedError:
            recovery = await refresher.recover_after_401(
                cam.ring_account_id, failed_token_version=token_version
            )
            if (
                recovery.status not in (RefreshStatus.ROTATED, RefreshStatus.ALREADY_ROTATED)
                or not recovery.access_token
            ):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Ring account requires re-authentication",
                ) from None
            try:
                sess = await active_ring_client.create_whep_session(
                    recovery.access_token,
                    camera_id,
                    offer_sdp=body.offer_sdp,
                    component_id=comp_id,
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Ring WHEP live view failed: {exc}",
                ) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Ring WHEP live view failed: {exc}",
            ) from exc

        return {
            "camera_id": camera_id,
            "answer_sdp": sess.answer_sdp,
            "session_url": sess.session_url,
        }

    @app.delete(
        "/v1/homes/{home_id}/cameras/{camera_id}/whep",
        dependencies=[Depends(require_home_write)],
    )
    async def close_camera_whep_stream(
        home_id: str, camera_id: str, body: WhepDeleteRequest
    ) -> dict[str, str]:
        """Close an active video-only WebRTC WHEP live stream."""
        await _ensure_schema()
        async with active_db.session() as session:
            cam = await session.get(CameraRow, camera_id)
        if cam is None or cam.home_id != home_id or not cam.ring_account_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found in home"
            )
        tok = await refresher.read_access_token(cam.ring_account_id)
        try:
            await active_ring_client.delete_whep_session(tok.access_token, body.session_url)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except Exception as exc:
            logger.info("whep_session_close_warning", camera_id=camera_id, error=str(exc))
        return {"status": "closed", "camera_id": camera_id}

    @app.post(
        "/v1/homes/{home_id}/cameras/{camera_id}/ingest-frame",
        dependencies=[Depends(require_home_write)],
    )
    async def ingest_live_camera_frame(
        home_id: str, camera_id: str, body: FrameIngestRequest
    ) -> dict[str, Any]:
        """Run ONNX pose detection + mandatory face-blur on a live video-only WHEP frame & persist preview."""
        await _ensure_schema()
        async with active_db.session() as session:
            cam = await session.get(CameraRow, camera_id)
        if cam is None or cam.home_id != home_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found in home"
            )
        raw_b64 = body.frame_jpeg_b64.strip()
        if "," in raw_b64 and raw_b64.startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1]
        try:
            jpeg_bytes = base64.b64decode(raw_b64, validate=True)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid base64 image payload"
            ) from exc
        arr = np.frombuffer(jpeg_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None or bgr.size == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Could not decode JPEG frame"
            )
        rt = _get_embedded_vision()
        live_frame = await rt.ingest_single_bgr_frame(
            home_id=home_id,
            camera_id=camera_id,
            frame_bgr=np.asarray(bgr, dtype=np.uint8),
            source_kind="whep_live_capture",
        )
        return {"status": "ok", "live_frame": live_frame}

    @app.post("/v1/homes/{home_id}/simulate", dependencies=[Depends(require_home_write)])
    async def run_home_pipeline_simulation(
        home_id: str, body: SimulationRunRequest
    ) -> dict[str, Any]:
        """Run an end-to-end `walk_through` or `fall_drill` simulation on a dedicated sandbox camera."""
        await _ensure_schema()
        now_ms = active_clock.now_ms()
        async with active_db.session() as session, session.begin():
            home = await session.get(HomeRow, home_id)
            if home is None:
                home = HomeRow(
                    home_id=home_id,
                    display_name=home_id,
                    created_at_ms=now_ms,
                    updated_at_ms=now_ms,
                )
                session.add(home)
                await session.flush()

            cam: CameraRow | None = None
            if body.camera_id:
                cand = await session.get(CameraRow, body.camera_id)
                if cand is not None and cand.home_id == home_id and cand.provider != "ring_partner":
                    cam = cand
            if cam is None:
                demo_cid = f"cam_demo_{home_id[:20]}"
                cam = await session.get(CameraRow, demo_cid)
                if cam is None:
                    cam = CameraRow(
                        camera_id=demo_cid,
                        home_id=home_id,
                        org_id=home.org_id,
                        room_name="Synthetic Drill Sandbox",
                        provider="replay_file",
                        power_source="wired",
                        online_status="online",
                        has_active_plan=True,
                        motion_events_enabled=True,
                        recording_access_enabled=True,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                    session.add(cam)
                    await session.flush()

            target_cam_id = cam.camera_id
            target_room = cam.room_name
            job_id = await queue.enqueue_job(
                session,
                home_id=home_id,
                camera_id=target_cam_id,
                job_type="synthetic_demo",
                payload={"scenario": body.scenario, "room_name": target_room},
                now_ms=now_ms,
            )

        outcome = await _await_or_execute_job(job_id)
        return {
            **outcome,
            "home_id": home_id,
            "camera_id": target_cam_id,
            "scenario": body.scenario,
        }

    @app.get("/v1/homes/{home_id}/incidents/{incident_id}")
    async def get_home_incident_detail(
        home_id: str,
        incident_id: str,
        response: Response,
        principal: TenantPrincipal = Depends(require_home_read),
    ) -> dict[str, Any]:
        """Inspect incident details & face-blurred frames inside the dashboard (records audit log)."""
        await _ensure_schema()
        async with active_db.session() as session:
            inc = await session.get(IncidentRow, incident_id)
        if inc is None or inc.home_id != home_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found in home"
            )
        view = await incident_service.record_media_view(
            incident_id=incident_id,
            actor=f"{principal.label} ({principal.role})",
            action="view_incident",
            channel="dashboard",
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
            "frame_metadata": view.frame_metadata,
            "detection_summary": view.detection_summary,
            "created_at_ms": view.created_at_ms,
            "disclaimer": view.disclaimer,
            "viewer_contact_name": principal.label,
        }

    @app.post("/v1/homes/{home_id}/incidents/{incident_id}/ack")
    async def ack_home_incident_from_dashboard(
        home_id: str,
        incident_id: str,
        body: AckSubmitRequest,
        principal: TenantPrincipal = Depends(require_home_write),
    ) -> dict[str, Any]:
        """Explicit POST acknowledgment of an incident from the authenticated Family Dashboard."""
        await _ensure_schema()
        async with active_db.session() as session:
            inc = await session.get(IncidentRow, incident_id)
        if inc is None or inc.home_id != home_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found in home"
            )
        updated = await incident_service.acknowledge_incident(
            incident_id=incident_id,
            action=body.action,
            actor=principal.label,
            channel="dashboard",
        )
        if updated is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found")
        await _clear_camera_incident_if_none_open(updated.home_id, updated.camera_id)
        return {
            "incident_id": updated.incident_id,
            "status": updated.status,
            "ack_action": updated.ack_action,
            "acked_by": updated.acked_by,
            "acked_channel": updated.acked_channel,
            "acked_at_ms": updated.acked_at_ms,
        }

    @app.delete(
        "/v1/homes/{home_id}/contacts/{contact_id}",
        dependencies=[Depends(require_home_write)],
    )
    async def delete_home_contact(home_id: str, contact_id: str) -> dict[str, str]:
        await _ensure_schema()
        async with active_db.session() as session, session.begin():
            row = await session.get(ContactRow, contact_id)
            if row is None or row.home_id != home_id:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Contact not found in home"
                )
            await session.execute(delete(ContactRow).where(ContactRow.contact_id == contact_id))
        return {"status": "deleted", "contact_id": contact_id}

    @app.delete(
        "/v1/homes/{home_id}/schedules/{schedule_id}",
        dependencies=[Depends(require_home_write)],
    )
    async def delete_caregiver_schedule(home_id: str, schedule_id: str) -> dict[str, str]:
        await _ensure_schema()
        async with active_db.session() as session, session.begin():
            row = await session.get(CaregiverScheduleRow, schedule_id)
            if row is None or row.home_id != home_id:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Schedule not found in home"
                )
            await session.execute(
                delete(CaregiverScheduleRow).where(CaregiverScheduleRow.schedule_id == schedule_id)
            )
        return {"status": "deleted", "schedule_id": schedule_id}

    @app.post(
        "/v1/homes/{home_id}/digests/generate",
        dependencies=[Depends(require_home_write)],
    )
    async def generate_home_digest_now(home_id: str) -> dict[str, Any]:
        """Rewrite today's plain-language summary from activity so far."""
        await _ensure_schema()
        now_ms = active_clock.now_ms()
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
        refreshed = await digest_service.generate_for_home(home_id, force=True)
        if refreshed is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Unable to generate digest"
            )
        row = refreshed.row
        metrics = json.loads(row.metrics_json)
        return {
            "digest_id": row.digest_id,
            "local_date": row.local_date,
            "summary_text": row.summary_text,
            "narrative_text": metrics.get("narrative"),
            "metrics": metrics,
            "sent_at_ms": row.sent_at_ms,
            "notified_at_ms": row.notified_at_ms,
            "newly_generated": refreshed.created,
        }

    # --- Phase 5: Alert Preferences, Chronological Timeline, Ask HearthGuard & Trends ---

    def _serialize_preferences(home: HomeRow) -> dict[str, Any]:
        thresholds = DetectionThresholds.model_validate(json.loads(home.thresholds_json))
        return {
            "home_id": home.home_id,
            "display_name": home.display_name,
            "timezone": home.timezone,
            "incident_retention_days": home.incident_retention_days,
            "morning_deadline_local": thresholds.morning_deadline_local,
            "max_quiet_hours": thresholds.max_quiet_hours,
            "bathroom_max_minutes": thresholds.bathroom_max_minutes,
            "night_window_start_local": thresholds.night_window_start_local,
            "night_window_end_local": thresholds.night_window_end_local,
            "night_out_of_bed_max_minutes": thresholds.night_out_of_bed_max_minutes,
            "night_restlessness_threshold": thresholds.night_restlessness_threshold,
            "daily_digest_local": thresholds.daily_digest_local,
            "morning_deadline_enabled": thresholds.morning_deadline_enabled,
            "max_quiet_hours_enabled": thresholds.max_quiet_hours_enabled,
            "bathroom_dwell_enabled": thresholds.bathroom_dwell_enabled,
            "night_out_of_bed_enabled": thresholds.night_out_of_bed_enabled,
            "night_door_alert_enabled": thresholds.night_door_alert_enabled,
            "night_restlessness_enabled": thresholds.night_restlessness_enabled,
            "caregiver_schedule_alerts_enabled": thresholds.caregiver_schedule_alerts_enabled,
            "daily_digest_enabled": thresholds.daily_digest_enabled,
            "mobility_tracking_enabled": thresholds.mobility_tracking_enabled,
            "scene_hazards_enabled": thresholds.scene_hazards_enabled,
            "vlm_ask_enabled": thresholds.vlm_ask_enabled,
        }

    @app.get("/v1/homes/{home_id}/preferences", dependencies=[Depends(require_home_read)])
    async def get_home_preferences(home_id: str) -> dict[str, Any]:
        await _ensure_schema()
        async with active_db.session() as session:
            home = await session.get(HomeRow, home_id)
            if home is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Home not found")
            return _serialize_preferences(home)

    @app.put("/v1/homes/{home_id}/preferences", dependencies=[Depends(require_home_write)])
    async def update_home_preferences(
        home_id: str, body: HomePreferencesUpdateRequest
    ) -> dict[str, Any]:
        await _ensure_schema()
        now_ms = active_clock.now_ms()
        updates = body.model_dump(exclude_none=True)
        retention_days = updates.pop("incident_retention_days", None)
        async with active_db.session() as session, session.begin():
            home = await session.get(HomeRow, home_id)
            if home is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Home not found")
            current = DetectionThresholds.model_validate(json.loads(home.thresholds_json))
            merged = current.model_copy(update=updates)
            home.thresholds_json = merged.model_dump_json()
            if isinstance(retention_days, int):
                home.incident_retention_days = retention_days
            home.updated_at_ms = now_ms
            return _serialize_preferences(home)

    @app.get("/v1/homes/{home_id}/timeline", dependencies=[Depends(require_home_read)])
    async def get_home_timeline(
        home_id: str,
        local_date: str | None = Query(default=None, alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"),
    ) -> dict[str, Any]:
        await _ensure_schema()
        result = await insights_service.get_timeline(home_id, local_date=local_date)
        if result is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Home not found")
        return result

    @app.post("/v1/homes/{home_id}/ask", dependencies=[Depends(require_home_read)])
    async def ask_hearthguard(home_id: str, body: AskHearthGuardRequest) -> dict[str, Any]:
        await _ensure_schema()
        result = await insights_service.answer_question(home_id, body.question)
        if result is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Home not found")
        return result

    @app.get("/v1/homes/{home_id}/trends", dependencies=[Depends(require_home_read)])
    async def get_home_trends(
        home_id: str,
        days: int = Query(default=56, ge=7, le=90),
    ) -> dict[str, Any]:
        await _ensure_schema()
        result = await insights_service.get_trends(home_id, days=days)
        if result is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Home not found")
        return result

    @app.get("/v1/rpm/homes/{home_id}/mobility", dependencies=[Depends(require_home_read)])
    async def get_rpm_home_mobility(
        home_id: str,
        days: int = Query(default=28, ge=7, le=90),
    ) -> dict[str, Any]:
        """B2B RPM/RTM passive pose mobility & routine API (zero biometrics, zero audio)."""
        await _ensure_schema()
        result = await insights_service.get_rpm_mobility(home_id, days=days)
        if result is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Home not found")
        return result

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
