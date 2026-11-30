"""Advisory-locked rotating OAuth token store and scheduler refresher (ADR-004).

Guarantees zero concurrent refresh races across backend/scheduler/vision replicas:
- Only `RingTokenRefresher` refreshes tokens, acquiring `pg_advisory_xact_lock` per `ring_account_id`.
- Inside the lock, checks `token_version` & `expires_at_ms` before calling Ring so a trailing caller
  never submits an already-spent rotating refresh token.
- On `invalid_grant`, halts retries, marks account `NEEDS_REAUTH`, and records an alertable error.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum

import structlog
from sqlalchemy import select

from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.crypto import TokenCipher
from hearthguard_core.db.models import RingAccountRow
from hearthguard_core.db.session import DatabaseManager
from hearthguard_ring_client.auth import (
    OAuthTokenResponse,
    RingAuthConfig,
    RingRefreshGrantRevokedError,
)
from hearthguard_ring_client.ring_partner import RingPartnerClient

logger = structlog.get_logger(__name__)


class RefreshStatus(StrEnum):
    ROTATED = "rotated"
    ALREADY_ROTATED = "already_rotated"
    NOT_DUE = "not_due"
    INACTIVE_ACCOUNT = "inactive_account"
    REVOKED_NEEDS_REAUTH = "revoked_needs_reauth"
    TRANSIENT_ERROR = "transient_error"


@dataclass(frozen=True)
class DecryptedTokenState:
    ring_account_id: str
    home_id: str
    access_token: str
    token_version: int
    expires_at_ms: int
    auth_status: str


@dataclass(frozen=True)
class RefreshOutcome:
    ring_account_id: str
    status: RefreshStatus
    token_version: int
    access_token: str | None = None
    error: str | None = None


class RingTokenRefresher:
    """Centralized, advisory-locked Ring OAuth token store & proactive rotation service."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        cipher: TokenCipher,
        ring_client: RingPartnerClient,
        auth_config: RingAuthConfig,
        clock: Clock | None = None,
        refresh_lead_sec: float = 1800.0,  # Refresh proactively at expires_at - 30m
    ) -> None:
        self._db = db
        self._cipher = cipher
        self._ring_client = ring_client
        self._auth_config = auth_config
        self._clock: Clock = clock or SystemClock()
        self._lead_ms = round(refresh_lead_sec * 1000)

    async def store_linked_account(
        self,
        *,
        ring_account_id: str,
        home_id: str,
        org_id: str = "family_default",
        token_response: OAuthTokenResponse,
        linking_mode: str = "partner_initiated_pkce",
    ) -> DecryptedTokenState:
        """Persist a newly linked Ring account with AES-256-GCM encrypted tokens."""
        now_ms = self._clock.now_ms()
        expires_at_ms = now_ms + token_response.expires_in * 1000
        enc_access = self._cipher.encrypt(token_response.access_token, aad=ring_account_id)
        enc_refresh = self._cipher.encrypt(token_response.refresh_token, aad=ring_account_id)

        async with (
            self._db.session() as session,
            session.begin(),
            self._db.advisory_xact_lock(session, f"ring_token_refresh:{ring_account_id}"),
        ):
            existing = await session.get(RingAccountRow, ring_account_id)
            if existing is None:
                row = RingAccountRow(
                    ring_account_id=ring_account_id,
                    home_id=home_id,
                    org_id=org_id,
                    linking_mode=linking_mode,
                    auth_status="ACTIVE",
                    access_token_enc=enc_access.ciphertext_b64,
                    refresh_token_enc=enc_refresh.ciphertext_b64,
                    token_kid=enc_access.kid,
                    token_version=1,
                    expires_at_ms=expires_at_ms,
                    scopes_json=json.dumps(token_response.scope_list()),
                    last_refresh_at_ms=now_ms,
                    last_error=None,
                    created_at_ms=now_ms,
                    updated_at_ms=now_ms,
                )
                session.add(row)
                version = 1
            else:
                existing.home_id = home_id
                existing.auth_status = "ACTIVE"
                existing.access_token_enc = enc_access.ciphertext_b64
                existing.refresh_token_enc = enc_refresh.ciphertext_b64
                existing.token_kid = enc_access.kid
                existing.token_version += 1
                existing.expires_at_ms = expires_at_ms
                existing.scopes_json = json.dumps(token_response.scope_list())
                existing.last_refresh_at_ms = now_ms
                existing.last_error = None
                existing.updated_at_ms = now_ms
                version = existing.token_version

        return DecryptedTokenState(
            ring_account_id=ring_account_id,
            home_id=home_id,
            access_token=token_response.access_token,
            token_version=version,
            expires_at_ms=expires_at_ms,
            auth_status="ACTIVE",
        )

    async def read_access_token(self, ring_account_id: str) -> DecryptedTokenState:
        """Worker-safe read-only fetch of decrypted access token (never triggers refresh)."""
        async with self._db.session() as session:
            row = await session.get(RingAccountRow, ring_account_id)
            if row is None:
                raise KeyError(f"Ring account '{ring_account_id}' not found")
            access_token = self._cipher.decrypt(
                row.access_token_enc,
                kid=row.token_kid,
                aad=ring_account_id,
            )
            return DecryptedTokenState(
                ring_account_id=row.ring_account_id,
                home_id=row.home_id,
                access_token=access_token,
                token_version=row.token_version,
                expires_at_ms=row.expires_at_ms,
                auth_status=row.auth_status,
            )

    async def recover_after_401(
        self,
        ring_account_id: str,
        *,
        failed_token_version: int,
    ) -> RefreshOutcome:
        """Worker HTTP 401 handler: re-read DB once before requesting advisory-locked refresh."""
        current = await self.read_access_token(ring_account_id)
        if current.auth_status != "ACTIVE":
            return RefreshOutcome(
                ring_account_id=ring_account_id,
                status=RefreshStatus.INACTIVE_ACCOUNT,
                token_version=current.token_version,
            )
        if current.token_version > failed_token_version:
            return RefreshOutcome(
                ring_account_id=ring_account_id,
                status=RefreshStatus.ALREADY_ROTATED,
                token_version=current.token_version,
                access_token=current.access_token,
            )
        return await self.refresh_account_locked(
            ring_account_id,
            force=True,
            expected_version=failed_token_version,
        )

    async def refresh_account_locked(
        self,
        ring_account_id: str,
        *,
        force: bool = False,
        expected_version: int | None = None,
    ) -> RefreshOutcome:
        """Rotate OAuth refresh token strictly under a Postgres transaction advisory lock."""
        now_ms = self._clock.now_ms()
        lock_key = f"ring_token_refresh:{ring_account_id}"

        async with (
            self._db.session() as session,
            session.begin(),
            self._db.advisory_xact_lock(session, lock_key),
        ):
            row = await session.get(RingAccountRow, ring_account_id)
            if row is None:
                raise KeyError(f"Ring account '{ring_account_id}' not found")

            if row.auth_status != "ACTIVE":
                return RefreshOutcome(
                    ring_account_id=ring_account_id,
                    status=RefreshStatus.INACTIVE_ACCOUNT,
                    token_version=row.token_version,
                )

            # Another concurrent caller rotated the token while we waited for the advisory lock
            if expected_version is not None and row.token_version > expected_version:
                fresh_access = self._cipher.decrypt(
                    row.access_token_enc, kid=row.token_kid, aad=ring_account_id
                )
                return RefreshOutcome(
                    ring_account_id=ring_account_id,
                    status=RefreshStatus.ALREADY_ROTATED,
                    token_version=row.token_version,
                    access_token=fresh_access,
                )

            if not force and row.expires_at_ms > (now_ms + self._lead_ms):
                fresh_access = self._cipher.decrypt(
                    row.access_token_enc, kid=row.token_kid, aad=ring_account_id
                )
                return RefreshOutcome(
                    ring_account_id=ring_account_id,
                    status=RefreshStatus.NOT_DUE,
                    token_version=row.token_version,
                    access_token=fresh_access,
                )

            current_refresh = self._cipher.decrypt(
                row.refresh_token_enc, kid=row.token_kid, aad=ring_account_id
            )
            try:
                rotated = await self._ring_client.refresh_access_token(
                    auth_config=self._auth_config,
                    refresh_token=current_refresh,
                )
            except RingRefreshGrantRevokedError as exc:
                row.auth_status = "NEEDS_REAUTH"
                row.last_error = str(exc)[:500]
                row.updated_at_ms = now_ms
                logger.error(
                    "ring_token_grant_revoked",
                    ring_account_id=ring_account_id,
                    home_id=row.home_id,
                )
                return RefreshOutcome(
                    ring_account_id=ring_account_id,
                    status=RefreshStatus.REVOKED_NEEDS_REAUTH,
                    token_version=row.token_version,
                    error=str(exc),
                )
            except Exception as exc:
                row.last_error = str(exc)[:500]
                row.updated_at_ms = now_ms
                logger.warning(
                    "ring_token_refresh_transient_error",
                    ring_account_id=ring_account_id,
                    error=str(exc),
                )
                return RefreshOutcome(
                    ring_account_id=ring_account_id,
                    status=RefreshStatus.TRANSIENT_ERROR,
                    token_version=row.token_version,
                    error=str(exc),
                )

            enc_access = self._cipher.encrypt(rotated.access_token, aad=ring_account_id)
            enc_refresh = self._cipher.encrypt(rotated.refresh_token, aad=ring_account_id)
            row.access_token_enc = enc_access.ciphertext_b64
            row.refresh_token_enc = enc_refresh.ciphertext_b64
            row.token_kid = enc_access.kid
            row.token_version += 1
            row.expires_at_ms = now_ms + rotated.expires_in * 1000
            row.last_refresh_at_ms = now_ms
            row.last_error = None
            row.updated_at_ms = now_ms

            logger.info(
                "ring_token_rotated",
                ring_account_id=ring_account_id,
                token_version=row.token_version,
                expires_at_ms=row.expires_at_ms,
            )
            return RefreshOutcome(
                ring_account_id=ring_account_id,
                status=RefreshStatus.ROTATED,
                token_version=row.token_version,
                access_token=rotated.access_token,
            )

    async def refresh_due_accounts(self) -> list[RefreshOutcome]:
        """Scheduled tick: refresh every ACTIVE account expiring within `refresh_lead_sec`."""
        cutoff_ms = self._clock.now_ms() + self._lead_ms
        async with self._db.session() as session:
            stmt = select(RingAccountRow.ring_account_id, RingAccountRow.token_version).where(
                RingAccountRow.auth_status == "ACTIVE",
                RingAccountRow.expires_at_ms <= cutoff_ms,
            )
            due = list((await session.execute(stmt)).all())

        outcomes: list[RefreshOutcome] = []
        for account_id, version in due:
            outcomes.append(
                await self.refresh_account_locked(
                    str(account_id),
                    force=False,
                    expected_version=int(version),
                )
            )
        return outcomes
