"""Multi-tenant per-home and per-organization scoped bearer token service."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from sqlalchemy import select

from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.db.models import HomeAccessTokenRow, HomeRow
from hearthguard_core.db.session import DatabaseManager

TenantRole = Literal["super_admin", "org_admin", "family_admin", "family_viewer"]


@dataclass(frozen=True)
class TenantPrincipal:
    """Authenticated caller identity with strict tenant scope."""

    role: TenantRole
    org_id: str | None
    home_id: str | None
    token_id: str | None
    label: str
    email: str | None = None
    auth_provider: str | None = None

    def can_access_home(
        self,
        target_home_id: str,
        *,
        target_org_id: str | None = None,
        require_write: bool = False,
    ) -> bool:
        """Fail-closed authorization check for a specific home resource."""
        if self.role == "super_admin":
            return True
        if self.role == "org_admin":
            return (
                self.org_id is not None
                and target_org_id is not None
                and self.org_id == target_org_id
            )
        if self.role == "family_admin":
            return self.home_id is not None and self.home_id == target_home_id
        if self.role == "family_viewer":
            return (
                (not require_write) and self.home_id is not None and self.home_id == target_home_id
            )
        return False


@dataclass(frozen=True)
class IssuedTenantToken:
    """Returned once upon token issuance; only the SHA-256 hash is persisted."""

    token_id: str
    raw_token: str
    token_prefix: str
    home_id: str | None
    org_id: str
    role: TenantRole
    label: str
    expires_at_ms: int | None


def hash_tenant_token(raw_token: str) -> str:
    """Return hex SHA-256 digest of a scoped bearer token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class TenantTokenService:
    """Issues, verifies, and revokes scoped multi-tenant home/org API tokens."""

    def __init__(self, *, db: DatabaseManager, clock: Clock | None = None) -> None:
        self.db = db
        self.clock = clock or SystemClock()

    async def issue_token(
        self,
        *,
        home_id: str | None,
        org_id: str = "family_default",
        role: TenantRole = "family_admin",
        label: str = "Family Dashboard Token",
        ttl_days: int | None = None,
    ) -> IssuedTenantToken:
        """Mint a new scoped bearer token and persist only its SHA-256 hash."""
        if role == "super_admin":
            raise ValueError("super_admin tokens cannot be minted in tenant token table")
        if role in ("family_admin", "family_viewer") and not home_id:
            raise ValueError(f"role={role} requires a specific home_id")
        if role == "org_admin" and not org_id:
            raise ValueError("org_admin role requires org_id")

        now_ms = self.clock.now_ms()
        prefix_kind = "hg_org_" if role == "org_admin" else "hg_home_"
        raw_token = f"{prefix_kind}{secrets.token_urlsafe(32)}"
        token_prefix = raw_token[:16]
        token_hash = hash_tenant_token(raw_token)
        token_id = str(uuid4())
        expires_at_ms = (
            now_ms + int(ttl_days * 86_400_000) if ttl_days is not None and ttl_days > 0 else None
        )

        async with self.db.session() as session, session.begin():
            resolved_org_id = org_id
            if home_id is not None:
                home = await session.get(HomeRow, home_id)
                if home is None:
                    session.add(
                        HomeRow(
                            home_id=home_id,
                            org_id=org_id,
                            display_name=home_id,
                            created_at_ms=now_ms,
                            updated_at_ms=now_ms,
                        )
                    )
                else:
                    resolved_org_id = home.org_id

            session.add(
                HomeAccessTokenRow(
                    token_id=token_id,
                    home_id=home_id,
                    org_id=resolved_org_id,
                    role=role,
                    label=label,
                    token_prefix=token_prefix,
                    token_hash_sha256=token_hash,
                    expires_at_ms=expires_at_ms,
                    created_at_ms=now_ms,
                )
            )

        return IssuedTenantToken(
            token_id=token_id,
            raw_token=raw_token,
            token_prefix=token_prefix,
            home_id=home_id,
            org_id=resolved_org_id,
            role=role,
            label=label,
            expires_at_ms=expires_at_ms,
        )

    async def verify_token(self, raw_token: str) -> TenantPrincipal | None:
        """Verify a raw scoped token against Postgres and update `last_used_at_ms`."""
        if not raw_token or not (
            raw_token.startswith("hg_home_") or raw_token.startswith("hg_org_")
        ):
            return None
        token_hash = hash_tenant_token(raw_token)
        now_ms = self.clock.now_ms()
        async with self.db.session() as session, session.begin():
            row = (
                await session.execute(
                    select(HomeAccessTokenRow).where(
                        HomeAccessTokenRow.token_hash_sha256 == token_hash
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            if row.revoked_at_ms is not None:
                return None
            if row.expires_at_ms is not None and now_ms > row.expires_at_ms:
                return None
            row.last_used_at_ms = now_ms
            if row.role == "org_admin":
                role_val: TenantRole = "org_admin"
            elif row.role == "family_admin":
                role_val = "family_admin"
            else:
                role_val = "family_viewer"
            return TenantPrincipal(
                role=role_val,
                org_id=row.org_id,
                home_id=row.home_id,
                token_id=row.token_id,
                label=row.label,
            )

    async def revoke_token(self, token_id: str, *, home_id: str | None = None) -> bool:
        """Revoke an existing token immediately (optionally scoped to `home_id`)."""
        now_ms = self.clock.now_ms()
        async with self.db.session() as session, session.begin():
            row = await session.get(HomeAccessTokenRow, token_id)
            if row is None:
                return False
            if home_id is not None and row.home_id != home_id:
                return False
            row.revoked_at_ms = now_ms
            return True

    async def list_home_tokens(self, home_id: str) -> list[HomeAccessTokenRow]:
        """List token metadata (never raw secrets or hashes) for a single home."""
        async with self.db.session() as session:
            return list(
                (
                    await session.execute(
                        select(HomeAccessTokenRow)
                        .where(HomeAccessTokenRow.home_id == home_id)
                        .order_by(HomeAccessTokenRow.created_at_ms.desc())
                    )
                ).scalars()
            )
