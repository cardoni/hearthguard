"""Ring OAuth 2.0 dual-mode linking (ADR-004), PKCE S256, and webhook HMAC-SHA256 verification."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

from pydantic import BaseModel, Field


@dataclass(frozen=True)
class PkcePair:
    """RFC 7636 PKCE S256 verifier, challenge, and unpredictable CSRF state."""

    code_verifier: str
    code_challenge: str
    state: str


def generate_pkce_pair() -> PkcePair:
    """Generate mandatory PKCE S256 verifier/challenge and unpredictable state."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    state = secrets.token_urlsafe(32)
    return PkcePair(code_verifier=verifier, code_challenge=challenge, state=state)


def verify_ring_webhook_signature(
    raw_body: bytes,
    signature_header: str | None,
    hmac_secret: str,
) -> bool:
    """Verify Ring `X-Signature: sha256=<hex>` in constant time over raw HTTP body bytes."""
    if not signature_header or not hmac_secret:
        return False
    prefix = "sha256="
    if not signature_header.startswith(prefix):
        return False
    provided_hex = signature_header[len(prefix) :].strip().lower()
    expected_hex = hmac.new(
        hmac_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(provided_hex, expected_hex)


class RingAuthConfig(BaseModel):
    """Ring OAuth configuration; scopes are strictly externalized until Phase 1 verification."""

    client_id: str
    client_secret: str
    redirect_uri: str
    # TODO(verify): Confirm exact certified OAuth scope names via Ring MCP & Portal Certify page.
    # Never hardcode unverified scopes; once certified, Ring scopes cannot be removed without support.
    scopes: list[str] = Field(default_factory=list)
    partner_authorize_url: str = (
        "https://account.ring.com/account/integrations/partner-link/authorize"
    )
    token_url: str = "https://oauth.ring.com/oauth/token"


class AuthLinkingStrategy(Protocol):
    """Dual-mode account linking abstraction (ADR-004)."""

    @property
    def mode_name(self) -> str: ...

    def build_authorize_url(self, config: RingAuthConfig, pkce: PkcePair) -> str: ...


class PartnerInitiatedPkceStrategy:
    """Partner-initiated OAuth 2.0 + mandatory PKCE S256 (non-Ring billing / staging)."""

    @property
    def mode_name(self) -> str:
        return "partner_initiated_pkce"

    def build_authorize_url(self, config: RingAuthConfig, pkce: PkcePair) -> str:
        params: dict[str, str] = {
            "response_type": "code",
            "client_id": config.client_id,
            "redirect_uri": config.redirect_uri,
            "state": pkce.state,
            "code_challenge": pkce.code_challenge,
            "code_challenge_method": "S256",
        }
        if config.scopes:
            params["scope"] = " ".join(config.scopes)
        return f"{config.partner_authorize_url}?{urlencode(params)}"


class RingInitiatedLinkingStrategy:
    """Ring-initiated / passwordless Appstore linking (Ring billing compatible)."""

    @property
    def mode_name(self) -> str:
        return "ring_initiated"

    def build_authorize_url(self, config: RingAuthConfig, pkce: PkcePair) -> str:
        # TODO(verify): Confirm Ring-initiated account link entrypoint URL from watchtower sample.
        raise NotImplementedError(
            "Ring-initiated linking flow is wired in Phase 1 after inspecting "
            "ring-appstore-watchtower-sample and Ring Developer Portal settings."
        )
