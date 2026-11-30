"""Automated Ring Appstore Certify & Safety Launch Preflight evaluator."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from typing import Any

from hearthguard_core.config import DetectionThresholds
from hearthguard_ring_client.auth import RingAuthConfig

FORBIDDEN_AUDIO_SCOPE_KEYWORDS: tuple[str, ...] = ("audio", "mic", "talk", "listen", "voice")


@dataclass(frozen=True)
class PreflightCheckItem:
    check_id: str
    passed: bool
    severity: str  # "BLOCKER" | "WARNING"
    detail: str


@dataclass(frozen=True)
class CertifyPreflightReport:
    overall_ready: bool
    blocker_count: int
    warning_count: int
    checks: list[PreflightCheckItem]

    def to_dict(self) -> dict[str, Any]:
        return {
            "overall_ready": self.overall_ready,
            "blocker_count": self.blocker_count,
            "warning_count": self.warning_count,
            "checks": [asdict(c) for c in self.checks],
        }


def evaluate_certify_preflight(
    *,
    is_postgres: bool,
    has_internal_api_key: bool,
    has_admin_api_key: bool,
    has_webhook_hmac_secret: bool,
    debug_ui_enabled: bool,
    auth_config: RingAuthConfig,
    has_deadman_url: bool,
    has_persistent_token_keyring: bool | None = None,
) -> CertifyPreflightReport:
    """Evaluate all safety, privacy, security, and Ring Certify preflight invariants."""
    persistent_keyring = (
        has_persistent_token_keyring
        if has_persistent_token_keyring is not None
        else bool(os.environ.get("HEARTHGUARD_TOKEN_ENCRYPTION_KEYS", "").strip())
    )
    defaults = DetectionThresholds()
    lowered_scopes = [s.lower() for s in auth_config.scopes]
    forbidden_scopes = [
        scope
        for scope in lowered_scopes
        if any(kw in scope for kw in FORBIDDEN_AUDIO_SCOPE_KEYWORDS)
    ]
    ring_creds_real = (
        bool(auth_config.client_id.strip())
        and auth_config.client_id != "unconfigured_client_id"
        and bool(auth_config.client_secret.strip())
        and auth_config.client_secret != "unconfigured_client_secret"
    )
    https_redirect = auth_config.redirect_uri.startswith("https://")

    checks: list[PreflightCheckItem] = [
        PreflightCheckItem(
            check_id="fail_closed_api_auth",
            passed=has_internal_api_key and has_admin_api_key,
            severity="BLOCKER",
            detail=(
                "Internal and Admin API keys configured."
                if (has_internal_api_key and has_admin_api_key)
                else "HEARTHGUARD_INTERNAL_API_KEY and HEARTHGUARD_ADMIN_API_KEY must be set."
            ),
        ),
        PreflightCheckItem(
            check_id="token_encryption_keyring",
            passed=persistent_keyring,
            severity="BLOCKER",
            detail=(
                "Persistent AES-256-GCM token keyring configured."
                if persistent_keyring
                else "HEARTHGUARD_TOKEN_ENCRYPTION_KEYS missing (ephemeral key loses OAuth tokens on restart)."
            ),
        ),
        PreflightCheckItem(
            check_id="webhook_hmac_secret",
            passed=has_webhook_hmac_secret,
            severity="BLOCKER",
            detail=(
                "Ring webhook HMAC secret configured."
                if has_webhook_hmac_secret
                else "RING_WEBHOOK_HMAC_SECRET missing; /webhooks/ring fails closed."
            ),
        ),
        PreflightCheckItem(
            check_id="debug_ui_disabled",
            passed=not debug_ui_enabled,
            severity="BLOCKER",
            detail=(
                "Debug pose-overlay UI disabled in production."
                if not debug_ui_enabled
                else "HEARTHGUARD_ENABLE_DEBUG_UI must be false before Certify submission."
            ),
        ),
        PreflightCheckItem(
            check_id="video_only_zero_audio_scopes",
            passed=len(forbidden_scopes) == 0,
            severity="BLOCKER",
            detail=(
                "Zero audio/mic/two-way-talk OAuth scopes requested (CA Penal Code §632)."
                if not forbidden_scopes
                else f"Forbidden audio scopes detected: {', '.join(forbidden_scopes)}"
            ),
        ),
        PreflightCheckItem(
            check_id="vlm_egress_disabled_by_default",
            passed=not defaults.vlm_enabled,
            severity="BLOCKER",
            detail=(
                "External VLM egress disabled by default pending Ring Partner Agreement verification."
                if not defaults.vlm_enabled
                else "vlm_enabled must default to False."
            ),
        ),
        PreflightCheckItem(
            check_id="postgres_backing_store",
            passed=is_postgres,
            severity="BLOCKER",
            detail=(
                "Postgres backing store active (advisory locks & SKIP LOCKED enabled)."
                if is_postgres
                else "SQLite active; attach Postgres and run Alembic 0001..0004 before staging/prod."
            ),
        ),
        PreflightCheckItem(
            check_id="ring_portal_credentials_and_scopes",
            passed=ring_creds_real and len(auth_config.scopes) > 0 and https_redirect,
            severity="BLOCKER",
            detail=(
                "Ring OAuth client_id, client_secret, HTTPS redirect_uri, and verified scopes configured."
                if (ring_creds_real and len(auth_config.scopes) > 0 and https_redirect)
                else "Configure real RING_CLIENT_ID, RING_CLIENT_SECRET, HTTPS RING_REDIRECT_URI, and verified RING_OAUTH_SCOPES."
            ),
        ),
        PreflightCheckItem(
            check_id="external_deadman_watchdog",
            passed=has_deadman_url,
            severity="WARNING",
            detail=(
                "External dead-man watchdog URL configured."
                if has_deadman_url
                else "DEADMAN_WATCHDOG_URL not configured (recommended before live beta)."
            ),
        ),
    ]

    blockers = [c for c in checks if not c.passed and c.severity == "BLOCKER"]
    warnings = [c for c in checks if not c.passed and c.severity == "WARNING"]
    return CertifyPreflightReport(
        overall_ready=len(blockers) == 0,
        blocker_count=len(blockers),
        warning_count=len(warnings),
        checks=checks,
    )
