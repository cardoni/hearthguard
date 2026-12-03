"""Google & Apple OpenID Connect (OIDC) authentication matched against existing users by email.

Security invariants:
- Never trust a client-supplied email address: every Google or Apple `id_token` is
  cryptographically verified against the provider's official JWKS (RS256/ES256), `iss`,
  `aud`, `exp`, and `nonce`.
- Public self-signup is disabled by default (`HEARTHGUARD_OAUTH_ALLOW_SIGNUP=false`):
  only existing enabled rows in the `users` table (or emails listed in
  `HEARTHGUARD_BOOTSTRAP_ADMIN_EMAILS`) may sign in.
- Apple client secrets are generated dynamically as short-lived ES256 JWTs from your `.p8`
  key so they never expire every 6 months.
- User sessions are signed `hg_sess_...` JWTs validated against the live `users` row so
  disabling a user or changing their role takes effect immediately.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlencode
from uuid import uuid4

import httpx
import jwt
import structlog
from jwt import InvalidTokenError, PyJWK
from sqlalchemy import select

from hearthguard_backend.tenant_auth import TenantPrincipal, TenantRole
from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.db.models import HomeRow, UserAccountRow
from hearthguard_core.db.session import DatabaseManager

log = structlog.get_logger(__name__)

OAuthProvider = Literal["google", "apple"]

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")

APPLE_AUTH_URL = "https://appleid.apple.com/auth/authorize"
APPLE_TOKEN_URL = "https://appleid.apple.com/auth/token"
APPLE_JWKS_URL = "https://appleid.apple.com/auth/keys"
APPLE_ISSUER = "https://appleid.apple.com"

SESSION_TOKEN_PREFIX = "hg_sess_"
STATE_TTL_SECONDS = 600
HANDOFF_TTL_SECONDS = 90
JWKS_CACHE_TTL_MS = 3_600_000


class OAuthAuthError(Exception):
    """Base error for OAuth/OIDC sign-in failures with HTTP status metadata."""

    def __init__(self, message: str, *, status_code: int = 400, code: str = "oauth_error") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class OAuthProviderNotConfiguredError(OAuthAuthError):
    """Raised when the requested OAuth provider credentials are not configured."""

    def __init__(self, provider: str) -> None:
        super().__init__(
            f"{provider.title()} Sign-In is not configured on this server yet.",
            status_code=503,
            code="provider_not_configured",
        )


class OAuthUserNotRegisteredError(OAuthAuthError):
    """Raised when a verified email does not match any existing HearthGuard user."""

    def __init__(self, email: str | None = None) -> None:
        hint = f" ({email})" if email else ""
        super().__init__(
            f"No HearthGuard account is registered for that email{hint}. "
            "New public sign-ups are not open yet — ask your family admin to add your email "
            "under Care & Rules -> Family Access.",
            status_code=403,
            code="user_not_registered",
        )


class OAuthUserDisabledError(OAuthAuthError):
    """Raised when the matched user account has been disabled."""

    def __init__(self) -> None:
        super().__init__(
            "This HearthGuard account has been disabled. Contact your family administrator.",
            status_code=403,
            code="user_disabled",
        )


def normalize_email(raw: str) -> str:
    """Normalize and validate an email address for case-insensitive matching."""
    cleaned = raw.strip().lower()
    if not cleaned or "@" not in cleaned or " " in cleaned or len(cleaned) > 254:
        raise ValueError("Invalid email address")
    local, _, domain = cleaned.partition("@")
    if not local or not domain or "." not in domain:
        raise ValueError("Invalid email address")
    return cleaned


def sanitize_next_path(raw: str | None) -> str:
    """Restrict post-login redirects to safe relative paths (prevents open redirects)."""
    if not raw:
        return "/dashboard"
    candidate = raw.strip()
    if not candidate.startswith("/") or candidate.startswith("//") or candidate.startswith("/\\"):
        return "/dashboard"
    if "\n" in candidate or "\r" in candidate:
        return "/dashboard"
    return candidate


def _normalize_pem(raw: str) -> str:
    """Accept raw PEM, escaped-newline PEM (`\\n`), or base64-encoded PEM."""
    text = raw.strip()
    if not text:
        return ""
    if "BEGIN PRIVATE KEY" in text or "BEGIN EC PRIVATE KEY" in text:
        return text.replace("\\n", "\n")
    try:
        decoded = base64.b64decode(text).decode("utf-8").strip()
        if "BEGIN PRIVATE KEY" in decoded or "BEGIN EC PRIVATE KEY" in decoded:
            return decoded
    except Exception:
        pass
    return text.replace("\\n", "\n")


def _parse_bool_claim(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return False


def _pkce_challenge_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@dataclass(frozen=True)
class OAuthConfig:
    """Runtime OAuth/OIDC configuration loaded from environment variables."""

    google_client_id: str = ""
    google_client_secret: str = ""
    apple_client_id: str = ""
    apple_team_id: str = ""
    apple_key_id: str = ""
    apple_private_key_pem: str = ""
    apple_client_secret_override: str = ""
    session_signing_secret: str = ""
    bootstrap_admin_emails: tuple[str, ...] = ()
    owner_admin_emails: tuple[str, ...] = ()
    allow_signup: bool = False
    session_ttl_days: int = 30

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id.strip() and self.google_client_secret.strip())

    @property
    def apple_enabled(self) -> bool:
        has_dynamic_key = bool(
            self.apple_team_id.strip()
            and self.apple_key_id.strip()
            and self.apple_private_key_pem.strip()
        )
        return bool(
            self.apple_client_id.strip()
            and (has_dynamic_key or self.apple_client_secret_override.strip())
        )

    @classmethod
    def from_env(cls, *, fallback_signing_secret: str = "") -> OAuthConfig:
        raw_bootstrap = os.environ.get("HEARTHGUARD_BOOTSTRAP_ADMIN_EMAILS", "")
        bootstrap_emails: list[str] = []
        for piece in raw_bootstrap.split(","):
            piece_clean = piece.strip()
            if not piece_clean:
                continue
            try:
                bootstrap_emails.append(normalize_email(piece_clean))
            except ValueError:
                log.warning("oauth.invalid_bootstrap_email_skipped")

        raw_owner = os.environ.get("HEARTHGUARD_OWNER_ADMIN_EMAILS", "")
        owner_emails: list[str] = []
        for piece in raw_owner.split(","):
            piece_clean = piece.strip()
            if not piece_clean:
                continue
            try:
                owner_emails.append(normalize_email(piece_clean))
            except ValueError:
                log.warning("oauth.invalid_owner_admin_email_skipped")
        resolved_owner_emails = (
            tuple(dict.fromkeys(owner_emails))
            if owner_emails
            else tuple(dict.fromkeys(bootstrap_emails))
        )

        signing = (
            os.environ.get("HEARTHGUARD_SESSION_SIGNING_SECRET", "").strip()
            or os.environ.get("HEARTHGUARD_ACK_SIGNING_SECRET", "").strip()
            or fallback_signing_secret.strip()
            or secrets.token_urlsafe(32)
        )
        allow_signup = os.environ.get("HEARTHGUARD_OAUTH_ALLOW_SIGNUP", "false").lower() in (
            "1",
            "true",
            "yes",
        )
        ttl_raw = os.environ.get("HEARTHGUARD_OAUTH_SESSION_TTL_DAYS", "30").strip()
        try:
            ttl_days = max(1, min(90, int(ttl_raw)))
        except ValueError:
            ttl_days = 30

        return cls(
            google_client_id=os.environ.get("HEARTHGUARD_GOOGLE_CLIENT_ID", "").strip(),
            google_client_secret=os.environ.get("HEARTHGUARD_GOOGLE_CLIENT_SECRET", "").strip(),
            apple_client_id=os.environ.get("HEARTHGUARD_APPLE_CLIENT_ID", "").strip(),
            apple_team_id=os.environ.get("HEARTHGUARD_APPLE_TEAM_ID", "").strip(),
            apple_key_id=os.environ.get("HEARTHGUARD_APPLE_KEY_ID", "").strip(),
            apple_private_key_pem=_normalize_pem(
                os.environ.get("HEARTHGUARD_APPLE_PRIVATE_KEY", "")
            ),
            apple_client_secret_override=os.environ.get(
                "HEARTHGUARD_APPLE_CLIENT_SECRET", ""
            ).strip(),
            session_signing_secret=signing,
            bootstrap_admin_emails=tuple(dict.fromkeys(bootstrap_emails)),
            owner_admin_emails=resolved_owner_emails,
            allow_signup=allow_signup,
            session_ttl_days=ttl_days,
        )


@dataclass(frozen=True)
class VerifiedOAuthIdentity:
    """Cryptographically verified Google or Apple OIDC identity."""

    provider: OAuthProvider
    subject: str
    email: str | None
    email_verified: bool
    display_name: str | None


@dataclass(frozen=True)
class OAuthStartResult:
    """Authorization redirect URL + signed OAuth state."""

    provider: OAuthProvider
    authorization_url: str
    state: str


@dataclass(frozen=True)
class OAuthSessionResult:
    """Issued HearthGuard session token and matched user metadata."""

    access_token: str
    provider: OAuthProvider
    user: dict[str, Any]
    expires_at_ms: int


@dataclass(frozen=True)
class OAuthCallbackResult:
    """One-time handoff code and sanitized destination after OAuth callback."""

    handoff_code: str
    next_path: str
    provider: OAuthProvider
    user: dict[str, Any]


def serialize_user_row(row: UserAccountRow) -> dict[str, Any]:
    """Serialize a UserAccountRow for API responses (never leaks internal secrets)."""
    return {
        "user_id": row.user_id,
        "email": row.email,
        "display_name": row.display_name,
        "role": row.role,
        "org_id": row.org_id,
        "home_id": row.home_id,
        "google_linked": bool(row.google_sub),
        "apple_linked": bool(row.apple_sub),
        "enabled": row.enabled,
        "last_login_at_ms": row.last_login_at_ms,
        "last_login_provider": row.last_login_provider,
        "created_at_ms": row.created_at_ms,
        "updated_at_ms": row.updated_at_ms,
    }


class OAuthAuthService:
    """Handles Google & Apple OIDC flows, JWKS verification, user matching, and session JWTs."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        config: OAuthConfig,
        clock: Clock | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self.clock = clock or SystemClock()
        self._http_client = http_client
        self._jwks_cache: dict[OAuthProvider, tuple[int, dict[str, Any]]] = {}
        self._consumed_jtis: dict[str, int] = {}

    def provider_status(self) -> dict[str, Any]:
        """Public non-secret status of configured OAuth providers."""
        return {
            "google": {
                "enabled": self.config.google_enabled,
                "label": "Google",
            },
            "apple": {
                "enabled": self.config.apple_enabled,
                "label": "Apple",
            },
            "signup_enabled": self.config.allow_signup,
        }

    def is_platform_owner(self, principal: TenantPrincipal) -> bool:
        """Fail-closed check restricting owner-only admin routes strictly to verified owner email(s)."""
        if principal.role != "super_admin":
            return False
        allowed = self.config.owner_admin_emails or self.config.bootstrap_admin_emails
        if not allowed or not principal.email:
            return False
        try:
            normalized = normalize_email(principal.email)
        except ValueError:
            return False
        return normalized in allowed

    def _prune_consumed(self, now_ms: int) -> None:
        expired = [jti for jti, exp_ms in self._consumed_jtis.items() if now_ms > exp_ms]
        for jti in expired:
            self._consumed_jtis.pop(jti, None)

    def _consume_jti(self, jti: str, exp_ms: int) -> None:
        now_ms = self.clock.now_ms()
        self._prune_consumed(now_ms)
        if jti in self._consumed_jtis:
            raise OAuthAuthError(
                "This sign-in link has already been used. Please try signing in again.",
                status_code=400,
                code="replayed_token",
            )
        self._consumed_jtis[jti] = exp_ms

    def _now_sec(self) -> int:
        return self.clock.now_ms() // 1000

    def _build_apple_client_secret(self) -> str:
        """Generate a short-lived ES256 client_secret JWT for Apple's token endpoint."""
        if self.config.apple_client_secret_override and not self.config.apple_private_key_pem:
            return self.config.apple_client_secret_override
        if not (
            self.config.apple_team_id
            and self.config.apple_key_id
            and self.config.apple_private_key_pem
            and self.config.apple_client_id
        ):
            raise OAuthProviderNotConfiguredError("apple")
        now_sec = self._now_sec()
        payload = {
            "iss": self.config.apple_team_id,
            "iat": now_sec,
            "exp": now_sec + 300,
            "aud": APPLE_ISSUER,
            "sub": self.config.apple_client_id,
        }
        return str(
            jwt.encode(
                payload,
                self.config.apple_private_key_pem,
                algorithm="ES256",
                headers={"kid": self.config.apple_key_id},
            )
        )

    async def _http_get_json(self, url: str) -> dict[str, Any]:
        if self._http_client is not None:
            resp = await self._http_client.get(url, timeout=10.0)
            resp.raise_for_status()
            return dict(resp.json())
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            return dict(resp.json())

    async def _http_post_form(self, url: str, data: dict[str, str]) -> dict[str, Any]:
        if self._http_client is not None:
            resp = await self._http_client.post(url, data=data, timeout=12.0)
        else:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.post(url, data=data)
        if resp.status_code >= 400:
            detail = "Token exchange failed with identity provider."
            try:
                body = resp.json()
                err = body.get("error_description") or body.get("error")
                if isinstance(err, str) and err.strip():
                    detail = f"Identity provider rejected sign-in: {err.strip()}"
            except Exception:
                pass
            raise OAuthAuthError(detail, status_code=401, code="token_exchange_failed")
        return dict(resp.json())

    async def _get_jwks(
        self, provider: OAuthProvider, *, force_refresh: bool = False
    ) -> dict[str, Any]:
        now_ms = self.clock.now_ms()
        cached = self._jwks_cache.get(provider)
        if not force_refresh and cached is not None and (now_ms - cached[0]) < JWKS_CACHE_TTL_MS:
            return cached[1]
        url = GOOGLE_JWKS_URL if provider == "google" else APPLE_JWKS_URL
        try:
            jwks = await self._http_get_json(url)
        except Exception as exc:
            raise OAuthAuthError(
                f"Unable to fetch {provider.title()} verification keys.",
                status_code=502,
                code="jwks_fetch_failed",
            ) from exc
        self._jwks_cache[provider] = (now_ms, jwks)
        return jwks

    async def verify_id_token(
        self,
        provider: OAuthProvider,
        id_token: str,
        *,
        expected_nonce: str | None = None,
    ) -> VerifiedOAuthIdentity:
        """Cryptographically verify a Google or Apple OIDC ID token against provider JWKS."""
        expected_aud = (
            self.config.google_client_id if provider == "google" else self.config.apple_client_id
        )
        if not expected_aud:
            raise OAuthProviderNotConfiguredError(provider)

        try:
            header = jwt.get_unverified_header(id_token)
        except InvalidTokenError as exc:
            raise OAuthAuthError(
                "Invalid identity token format.", status_code=401, code="invalid_id_token"
            ) from exc

        alg = str(header.get("alg", ""))
        kid = str(header.get("kid", ""))
        if alg not in ("RS256", "ES256") or not kid:
            raise OAuthAuthError(
                "Unsupported identity token signing algorithm.",
                status_code=401,
                code="invalid_id_token_alg",
            )

        jwks = await self._get_jwks(provider, force_refresh=False)
        matching = [k for k in jwks.get("keys", []) if isinstance(k, dict) and k.get("kid") == kid]
        if not matching:
            jwks = await self._get_jwks(provider, force_refresh=True)
            matching = [
                k for k in jwks.get("keys", []) if isinstance(k, dict) and k.get("kid") == kid
            ]
        if not matching:
            raise OAuthAuthError(
                f"Signing key not found in {provider.title()} JWKS.",
                status_code=401,
                code="jwks_key_not_found",
            )

        public_key = PyJWK.from_dict(matching[0]).key
        valid_issuers = list(GOOGLE_ISSUERS) if provider == "google" else [APPLE_ISSUER]

        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key=public_key,
                algorithms=[alg],
                audience=expected_aud,
                issuer=valid_issuers,
                options={"require": ["sub", "exp", "iss", "aud"]},
            )
        except InvalidTokenError as exc:
            raise OAuthAuthError(
                f"{provider.title()} identity verification failed.",
                status_code=401,
                code="invalid_id_token",
            ) from exc

        if expected_nonce is not None and str(claims.get("nonce", "")) != expected_nonce:
            raise OAuthAuthError(
                "Sign-in verification nonce mismatch. Please try again.",
                status_code=401,
                code="nonce_mismatch",
            )

        subject = str(claims.get("sub", "")).strip()
        if not subject:
            raise OAuthAuthError(
                "Identity token is missing a subject identifier.",
                status_code=401,
                code="missing_sub",
            )

        raw_email = claims.get("email")
        normalized_email: str | None = None
        if isinstance(raw_email, str) and raw_email.strip():
            try:
                normalized_email = normalize_email(raw_email)
            except ValueError:
                normalized_email = None

        email_verified = _parse_bool_claim(claims.get("email_verified"))
        name_val = claims.get("name")
        display_name = name_val.strip() if isinstance(name_val, str) and name_val.strip() else None

        return VerifiedOAuthIdentity(
            provider=provider,
            subject=subject,
            email=normalized_email,
            email_verified=email_verified,
            display_name=display_name,
        )

    def start_authorization(
        self,
        *,
        provider: OAuthProvider,
        redirect_uri: str,
        next_path: str | None = None,
    ) -> OAuthStartResult:
        """Build Google or Apple OAuth authorization URL with signed anti-CSRF state & PKCE."""
        if provider == "google" and not self.config.google_enabled:
            raise OAuthProviderNotConfiguredError("google")
        if provider == "apple" and not self.config.apple_enabled:
            raise OAuthProviderNotConfiguredError("apple")

        safe_next = sanitize_next_path(next_path)
        nonce = secrets.token_urlsafe(24)
        jti = str(uuid4())
        code_verifier = secrets.token_urlsafe(48) if provider == "google" else ""
        now_sec = self._now_sec()
        state_payload = {
            "typ": "hg_oauth_state",
            "jti": jti,
            "provider": provider,
            "nonce": nonce,
            "redirect_uri": redirect_uri,
            "next_path": safe_next,
            "cv": code_verifier,
            "iat": now_sec,
            "exp": now_sec + STATE_TTL_SECONDS,
        }
        state_token = str(
            jwt.encode(state_payload, self.config.session_signing_secret, algorithm="HS256")
        )

        if provider == "google":
            params = {
                "client_id": self.config.google_client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state_token,
                "nonce": nonce,
                "code_challenge": _pkce_challenge_s256(code_verifier),
                "code_challenge_method": "S256",
                "prompt": "select_account",
            }
            auth_url = f"{GOOGLE_AUTH_URL}?{urlencode(params)}"
        else:
            params = {
                "client_id": self.config.apple_client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "response_mode": "form_post",
                "scope": "name email",
                "state": state_token,
                "nonce": nonce,
            }
            auth_url = f"{APPLE_AUTH_URL}?{urlencode(params)}"

        return OAuthStartResult(provider=provider, authorization_url=auth_url, state=state_token)

    async def ensure_bootstrap_admins(self) -> int:
        """Ensure emails configured in `HEARTHGUARD_BOOTSTRAP_ADMIN_EMAILS` exist as super_admin."""
        if not self.config.bootstrap_admin_emails:
            return 0
        now_ms = self.clock.now_ms()
        created = 0
        async with self.db.session() as session, session.begin():
            for email in self.config.bootstrap_admin_emails:
                existing = (
                    await session.execute(
                        select(UserAccountRow).where(UserAccountRow.email == email)
                    )
                ).scalar_one_or_none()
                if existing is None:
                    local_name = email.split("@", 1)[0].replace(".", " ").replace("_", " ").title()
                    session.add(
                        UserAccountRow(
                            user_id=str(uuid4()),
                            email=email,
                            display_name=local_name or "Owner Admin",
                            role="super_admin",
                            org_id="family_default",
                            home_id=None,
                            enabled=True,
                            created_at_ms=now_ms,
                            updated_at_ms=now_ms,
                        )
                    )
                    created += 1
        return created

    async def _match_existing_user(
        self,
        identity: VerifiedOAuthIdentity,
        *,
        fallback_display_name: str | None = None,
    ) -> UserAccountRow:
        """Match a verified Google/Apple identity strictly to an existing enabled user row."""
        await self.ensure_bootstrap_admins()
        now_ms = self.clock.now_ms()

        async with self.db.session() as session, session.begin():
            # 1) Match by stable provider subject ID first (handles Apple Hide My Email & repeats)
            if identity.provider == "google":
                row = (
                    await session.execute(
                        select(UserAccountRow).where(UserAccountRow.google_sub == identity.subject)
                    )
                ).scalar_one_or_none()
            else:
                row = (
                    await session.execute(
                        select(UserAccountRow).where(UserAccountRow.apple_sub == identity.subject)
                    )
                ).scalar_one_or_none()

            # 2) Otherwise match by verified email address
            if row is None:
                if not identity.email or not identity.email_verified:
                    raise OAuthAuthError(
                        f"{identity.provider.title()} did not provide a verified email address.",
                        status_code=403,
                        code="unverified_email",
                    )
                row = (
                    await session.execute(
                        select(UserAccountRow).where(UserAccountRow.email == identity.email)
                    )
                ).scalar_one_or_none()

            if row is None:
                # Public signup is intentionally disabled: never auto-create accounts
                raise OAuthUserNotRegisteredError(identity.email)

            if not row.enabled:
                raise OAuthUserDisabledError()

            # Guard against subject-ID mismatch takeover on an already-linked provider
            if identity.provider == "google":
                if row.google_sub is not None and row.google_sub != identity.subject:
                    raise OAuthAuthError(
                        "This email is already linked to a different Google account.",
                        status_code=403,
                        code="provider_subject_mismatch",
                    )
                row.google_sub = identity.subject
            else:
                if row.apple_sub is not None and row.apple_sub != identity.subject:
                    raise OAuthAuthError(
                        "This email is already linked to a different Apple account.",
                        status_code=403,
                        code="provider_subject_mismatch",
                    )
                row.apple_sub = identity.subject

            # Update display name if currently generic and provider gave a nicer name
            chosen_name = identity.display_name or fallback_display_name
            if chosen_name and (not row.display_name or row.display_name == row.email):
                row.display_name = chosen_name[:128]

            row.last_login_at_ms = now_ms
            row.last_login_provider = identity.provider
            row.updated_at_ms = now_ms
            await session.flush()
            session.expunge(row)
            return row

    def _mint_session_token(self, user: UserAccountRow, provider: OAuthProvider) -> tuple[str, int]:
        now_sec = self._now_sec()
        exp_sec = now_sec + (self.config.session_ttl_days * 86_400)
        payload = {
            "typ": "hg_user_session",
            "sub": user.user_id,
            "email": user.email,
            "provider": provider,
            "iat": now_sec,
            "exp": exp_sec,
        }
        encoded = str(jwt.encode(payload, self.config.session_signing_secret, algorithm="HS256"))
        return f"{SESSION_TOKEN_PREFIX}{encoded}", exp_sec * 1000

    async def complete_callback(
        self,
        *,
        provider: OAuthProvider,
        code: str,
        state: str,
        redirect_uri: str,
        user_json: str | None = None,
    ) -> OAuthCallbackResult:
        """Verify state, exchange authorization code, verify ID token, and match existing user."""
        if not code.strip() or not state.strip():
            raise OAuthAuthError(
                "Missing authorization code or state parameter.",
                status_code=400,
                code="missing_oauth_params",
            )

        try:
            state_claims: dict[str, Any] = jwt.decode(
                state,
                key=self.config.session_signing_secret,
                algorithms=["HS256"],
                options={"require": ["typ", "jti", "provider", "nonce", "redirect_uri", "exp"]},
            )
        except InvalidTokenError as exc:
            raise OAuthAuthError(
                "Sign-in session expired or invalid. Please try signing in again.",
                status_code=400,
                code="invalid_state",
            ) from exc

        if (
            state_claims.get("typ") != "hg_oauth_state"
            or state_claims.get("provider") != provider
            or state_claims.get("redirect_uri") != redirect_uri
        ):
            raise OAuthAuthError(
                "Sign-in state verification failed.", status_code=400, code="state_mismatch"
            )

        self._consume_jti(str(state_claims["jti"]), int(state_claims["exp"]) * 1000)

        if provider == "google":
            if not self.config.google_enabled:
                raise OAuthProviderNotConfiguredError("google")
            token_resp = await self._http_post_form(
                GOOGLE_TOKEN_URL,
                {
                    "client_id": self.config.google_client_id,
                    "client_secret": self.config.google_client_secret,
                    "code": code.strip(),
                    "code_verifier": str(state_claims.get("cv", "")),
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                },
            )
        else:
            if not self.config.apple_enabled:
                raise OAuthProviderNotConfiguredError("apple")
            token_resp = await self._http_post_form(
                APPLE_TOKEN_URL,
                {
                    "client_id": self.config.apple_client_id,
                    "client_secret": self._build_apple_client_secret(),
                    "code": code.strip(),
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                },
            )

        id_token = str(token_resp.get("id_token", "")).strip()
        if not id_token:
            raise OAuthAuthError(
                f"{provider.title()} did not return an identity token.",
                status_code=401,
                code="missing_id_token",
            )

        identity = await self.verify_id_token(
            provider, id_token, expected_nonce=str(state_claims["nonce"])
        )

        # Apple sends the user's name only once via form_post `user` JSON payload
        apple_name: str | None = None
        if provider == "apple" and user_json:
            try:
                parsed_user = json.loads(user_json)
                name_obj = parsed_user.get("name") if isinstance(parsed_user, dict) else None
                if isinstance(name_obj, dict):
                    parts = [
                        str(name_obj.get("firstName", "")).strip(),
                        str(name_obj.get("lastName", "")).strip(),
                    ]
                    joined = " ".join(p for p in parts if p)
                    if joined:
                        apple_name = joined
            except Exception:
                pass

        user_row = await self._match_existing_user(identity, fallback_display_name=apple_name)
        now_sec = self._now_sec()
        handoff_payload = {
            "typ": "hg_oauth_handoff",
            "jti": str(uuid4()),
            "sub": user_row.user_id,
            "provider": provider,
            "iat": now_sec,
            "exp": now_sec + HANDOFF_TTL_SECONDS,
        }
        handoff_code = str(
            jwt.encode(handoff_payload, self.config.session_signing_secret, algorithm="HS256")
        )
        next_path = sanitize_next_path(str(state_claims.get("next_path", "/dashboard")))
        return OAuthCallbackResult(
            handoff_code=handoff_code,
            next_path=next_path,
            provider=provider,
            user=serialize_user_row(user_row),
        )

    async def redeem_handoff_code(self, handoff_code: str) -> OAuthSessionResult:
        """Exchange a single-use 90-second OAuth handoff code for a HearthGuard session token."""
        try:
            claims: dict[str, Any] = jwt.decode(
                handoff_code.strip(),
                key=self.config.session_signing_secret,
                algorithms=["HS256"],
                options={"require": ["typ", "jti", "sub", "provider", "exp"]},
            )
        except InvalidTokenError as exc:
            raise OAuthAuthError(
                "Sign-in confirmation code expired. Please sign in again.",
                status_code=401,
                code="invalid_handoff_code",
            ) from exc

        if claims.get("typ") != "hg_oauth_handoff":
            raise OAuthAuthError(
                "Invalid sign-in confirmation code.", status_code=401, code="invalid_handoff_code"
            )

        self._consume_jti(str(claims["jti"]), int(claims["exp"]) * 1000)

        user_id = str(claims["sub"])
        provider_raw = str(claims["provider"])
        provider: OAuthProvider = "apple" if provider_raw == "apple" else "google"

        async with self.db.session() as session:
            user_row = await session.get(UserAccountRow, user_id)
        if user_row is None:
            raise OAuthUserNotRegisteredError()
        if not user_row.enabled:
            raise OAuthUserDisabledError()

        access_token, expires_at_ms = self._mint_session_token(user_row, provider)
        return OAuthSessionResult(
            access_token=access_token,
            provider=provider,
            user=serialize_user_row(user_row),
            expires_at_ms=expires_at_ms,
        )

    async def exchange_id_token(
        self, *, provider: OAuthProvider, id_token: str
    ) -> OAuthSessionResult:
        """Verify a Google/Apple ID token directly (ideal for future native mobile apps)."""
        identity = await self.verify_id_token(provider, id_token)
        user_row = await self._match_existing_user(identity)
        access_token, expires_at_ms = self._mint_session_token(user_row, provider)
        return OAuthSessionResult(
            access_token=access_token,
            provider=provider,
            user=serialize_user_row(user_row),
            expires_at_ms=expires_at_ms,
        )

    async def verify_session_token(self, raw_token: str) -> TenantPrincipal | None:
        """Verify a `hg_sess_...` JWT and resolve live permissions from the `users` table."""
        if not raw_token or not raw_token.startswith(SESSION_TOKEN_PREFIX):
            return None
        encoded = raw_token[len(SESSION_TOKEN_PREFIX) :]
        try:
            claims: dict[str, Any] = jwt.decode(
                encoded,
                key=self.config.session_signing_secret,
                algorithms=["HS256"],
                options={"require": ["typ", "sub", "exp"]},
            )
        except InvalidTokenError:
            return None

        if claims.get("typ") != "hg_user_session":
            return None

        user_id = str(claims["sub"])
        provider = str(claims.get("provider", "")) or None
        async with self.db.session() as session:
            row = await session.get(UserAccountRow, user_id)
        if row is None or not row.enabled:
            return None

        role_val: TenantRole
        if row.role == "super_admin":
            role_val = "super_admin"
        elif row.role == "org_admin":
            role_val = "org_admin"
        elif row.role == "family_admin":
            role_val = "family_admin"
        else:
            role_val = "family_viewer"

        return TenantPrincipal(
            role=role_val,
            org_id=row.org_id,
            home_id=row.home_id,
            token_id=row.user_id,
            label=row.display_name,
            email=row.email,
            auth_provider=provider,
        )

    async def upsert_user(
        self,
        *,
        email: str,
        display_name: str,
        role: TenantRole,
        home_id: str | None,
        org_id: str = "family_default",
        enabled: bool = True,
    ) -> UserAccountRow:
        """Create or update an authorized user email for Google/Apple sign-in."""
        clean_email = normalize_email(email)
        clean_name = display_name.strip() or clean_email.split("@", 1)[0]
        if role in ("family_admin", "family_viewer") and not home_id:
            raise ValueError(f"role={role} requires home_id")
        now_ms = self.clock.now_ms()

        async with self.db.session() as session, session.begin():
            resolved_org_id = org_id
            if home_id is not None:
                home = await session.get(HomeRow, home_id)
                if home is not None:
                    resolved_org_id = home.org_id

            existing = (
                await session.execute(
                    select(UserAccountRow).where(UserAccountRow.email == clean_email)
                )
            ).scalar_one_or_none()
            if existing is not None:
                existing.display_name = clean_name[:128]
                existing.role = role
                existing.org_id = resolved_org_id
                existing.home_id = home_id
                existing.enabled = enabled
                existing.updated_at_ms = now_ms
                await session.flush()
                session.expunge(existing)
                return existing

            created = UserAccountRow(
                user_id=str(uuid4()),
                email=clean_email,
                display_name=clean_name[:128],
                role=role,
                org_id=resolved_org_id,
                home_id=home_id,
                enabled=enabled,
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
            session.add(created)
            await session.flush()
            session.expunge(created)
            return created

    async def list_home_users(self, home_id: str) -> list[UserAccountRow]:
        """List authorized sign-in user accounts scoped to a specific home."""
        await self.ensure_bootstrap_admins()
        async with self.db.session() as session:
            return list(
                (
                    await session.execute(
                        select(UserAccountRow)
                        .where(UserAccountRow.home_id == home_id)
                        .order_by(UserAccountRow.created_at_ms.desc())
                    )
                ).scalars()
            )

    async def list_all_users(self) -> list[UserAccountRow]:
        """List all authorized user accounts (super_admin only)."""
        await self.ensure_bootstrap_admins()
        async with self.db.session() as session:
            return list(
                (
                    await session.execute(
                        select(UserAccountRow).order_by(UserAccountRow.created_at_ms.desc())
                    )
                ).scalars()
            )

    async def delete_user(self, user_id: str, *, home_id: str | None = None) -> bool:
        """Delete an authorized sign-in user (optionally scoped to `home_id`)."""
        async with self.db.session() as session, session.begin():
            row = await session.get(UserAccountRow, user_id)
            if row is None:
                return False
            if home_id is not None and row.home_id != home_id:
                return False
            await session.delete(row)
            return True
