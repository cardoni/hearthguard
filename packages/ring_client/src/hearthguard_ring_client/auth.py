"""Ring OAuth 2.0 dual-mode linking (ADR-004), PKCE S256, nonce signing, and webhook HMAC verification."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

from pydantic import BaseModel, Field

DEFAULT_RING_NONCE_MAX_SKEW_SEC: float = 600.0


class RingAuthError(RuntimeError):
    """Base error for Ring OAuth and token lifecycle failures."""


class RingUnauthorizedError(RingAuthError):
    """Raised when api.amazonvision.com returns HTTP 401."""


class RingRefreshGrantRevokedError(RingAuthError):
    """Raised when oauth.ring.com returns `invalid_grant` (spent/revoked refresh token)."""


@dataclass(frozen=True)
class PkcePair:
    """RFC 7636 PKCE S256 verifier, challenge, and unpredictable CSRF state."""

    code_verifier: str
    code_challenge: str
    state: str


class OAuthTokenResponse(BaseModel):
    """Normalized OAuth 2.0 token response from https://oauth.ring.com/oauth/token."""

    access_token: str
    refresh_token: str
    expires_in: int = Field(default=14400, gt=0)
    token_type: str = "Bearer"
    scope: str = ""
    # Stable user identity key (Ring Account ID — never email/name)
    ring_account_id: str | None = None

    def scope_list(self) -> list[str]:
        return [s for s in self.scope.split() if s]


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


def compute_ring_nonce_signature(nonce: str, hmac_secret: str) -> str:
    """Compute Ring HMAC-SHA256 nonce signature as URL-safe Base64 without padding (§3)."""
    digest = hmac.new(
        hmac_secret.encode("utf-8"),
        nonce.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def verify_ring_nonce_signature(nonce: str, provided_sig: str | None, hmac_secret: str) -> bool:
    """Constant-time verification of a Ring HMAC nonce signature."""
    if not nonce or not provided_sig or not hmac_secret:
        return False
    expected = compute_ring_nonce_signature(nonce, hmac_secret)
    return hmac.compare_digest(provided_sig.strip(), expected)


def parse_ring_link_timestamp_ms(time_str: str) -> int | None:
    """Parse Ring Account Link `time` query parameter to epoch milliseconds.

    Official Ring Appstore docs pass Unix epoch milliseconds (e.g. `1771130906289`);
    10-digit Unix epoch seconds are normalized defensively.
    """
    raw = time_str.strip()
    if not raw or not raw.isdigit():
        return None
    value = int(raw)
    if value <= 0:
        return None
    if value < 100_000_000_000:
        return value * 1000
    return value


def compute_ring_account_link_nonce(
    time_str: str,
    ring_account_id: str,
    hmac_secret: str,
) -> str:
    """Compute Ring one-way Account Link HMAC-SHA256 nonce (URL-safe Base64 without `=` padding).

    TODO(verify): Confirm exact `{time}:{account_id}` ordering on the first live staging link
    from the Ring mobile app.
    """
    message = f"{time_str.strip()}:{ring_account_id}".encode()
    digest = hmac.new(hmac_secret.encode("utf-8"), message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def verify_ring_account_link_nonce(
    *,
    nonce: str,
    time_str: str,
    ring_account_id: str,
    hmac_secret: str,
    now_ms: int,
    max_skew_sec: float = DEFAULT_RING_NONCE_MAX_SKEW_SEC,
) -> bool:
    """Verify Ring Account Link `nonce` and `time` within the 600s freshness window."""
    if not nonce or not time_str or not ring_account_id or not hmac_secret:
        return False
    ts_ms = parse_ring_link_timestamp_ms(time_str)
    if ts_ms is None:
        return False
    max_skew_ms = max(0, round(max_skew_sec * 1000))
    if abs(now_ms - ts_ms) > max_skew_ms:
        return False
    expected = compute_ring_account_link_nonce(time_str, ring_account_id, hmac_secret)
    return hmac.compare_digest(nonce.strip(), expected)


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
    """Ring-initiated / passwordless one-way Appstore linking (Ring Private & Public Apps)."""

    @property
    def mode_name(self) -> str:
        return "ring_initiated"

    def build_authorize_url(self, config: RingAuthConfig, pkce: PkcePair) -> str:
        del config, pkce
        raise RingAuthError(
            "Ring-initiated one-way linking starts inside the Ring app; Ring calls "
            "POST /auth/ring/token (Token Exchange URL) and redirects users to "
            "GET /auth/ring/link (Account Link URL)."
        )

    def match_account_id(
        self,
        *,
        nonce: str,
        time_str: str,
        candidate_account_ids: Sequence[str],
        hmac_secret: str,
        now_ms: int,
        max_skew_sec: float = DEFAULT_RING_NONCE_MAX_SKEW_SEC,
    ) -> str | None:
        """Match a Ring Account Link `nonce`+`time` against candidate Ring Account IDs.

        Scans all candidates without early return to avoid timing side-channels.
        """
        if not nonce or not time_str or not hmac_secret or not candidate_account_ids:
            return None
        ts_ms = parse_ring_link_timestamp_ms(time_str)
        if ts_ms is None:
            return None
        max_skew_ms = max(0, round(max_skew_sec * 1000))
        if abs(now_ms - ts_ms) > max_skew_ms:
            return None

        provided = nonce.strip()
        matched: str | None = None
        for account_id in candidate_account_ids:
            if not account_id:
                continue
            expected = compute_ring_account_link_nonce(time_str, account_id, hmac_secret)
            if hmac.compare_digest(provided, expected) and matched is None:
                matched = account_id
        return matched
