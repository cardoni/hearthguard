"""48-hour simulated Ring OAuth token-rotation soak test + AES-GCM key rotation verification.

Verifies Phase 1 acceptance criterion:
- Token rotation survives 48 simulated hours under concurrent scheduler + worker 401 storms
  with ZERO spent refresh-token reuse violations against a strict single-use OAuth server.
- Zero-downtime AES-256-GCM key rotation (`k1 -> k2`) and `invalid_grant` -> `NEEDS_REAUTH` halt.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from hearthguard_backend.token_refresher import RefreshStatus, RingTokenRefresher
from hearthguard_core.clock import SimulatedClock
from hearthguard_core.crypto import TokenCipher, TokenCryptoError, generate_encryption_key_b64
from hearthguard_core.db.models import HomeRow, RingAccountRow
from hearthguard_core.db.session import DatabaseManager
from hearthguard_ring_client.auth import OAuthTokenResponse, RingAuthConfig
from hearthguard_ring_client.fake_server import FakeRingPartnerServer
from hearthguard_ring_client.ring_partner import RingPartnerClient


async def test_48h_token_rotation_soak_zero_reuse_lockouts() -> None:
    clock = SimulatedClock(start_ms=1_764_460_800_000)
    fake_ring = FakeRingPartnerServer(clock=clock, access_ttl_sec=14400)  # 4h access TTL
    access0, refresh0 = fake_ring.seed_account("ring_acct_uncle_01")

    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    cipher = TokenCipher.from_b64_keyring({"k1": generate_encryption_key_b64()}, primary_kid="k1")
    auth_cfg = RingAuthConfig(
        client_id="cid",
        client_secret="csec",
        redirect_uri="https://hearthguard-backend.fly.dev/auth/ring/callback",
        token_url="https://oauth.ring.com/oauth/token",
    )
    ring_client = RingPartnerClient(
        http_client=httpx.AsyncClient(transport=fake_ring.as_httpx_transport()),
        base_backoff_sec=0.001,
    )
    refresher = RingTokenRefresher(
        db=db,
        cipher=cipher,
        ring_client=ring_client,
        auth_config=auth_cfg,
        clock=clock,
        refresh_lead_sec=1800.0,  # Refresh at T-30m (every ~3.5h)
    )

    try:
        async with db.session() as session, session.begin():
            session.add(
                HomeRow(
                    home_id="home_uncle",
                    display_name="Uncle Apartment",
                    created_at_ms=clock.now_ms(),
                    updated_at_ms=clock.now_ms(),
                )
            )
        await refresher.store_linked_account(
            ring_account_id="ring_acct_uncle_01",
            home_id="home_uncle",
            token_response=OAuthTokenResponse(
                access_token=access0,
                refresh_token=refresh0,
                expires_in=14400,
                ring_account_id="ring_acct_uncle_01",
            ),
        )

        # Simulate 48 hours in 30-minute increments (96 ticks -> ~13 proactive rotations)
        for tick_idx in range(96):
            clock.advance(1800.0)
            current = await refresher.read_access_token("ring_acct_uncle_01")

            # Launch concurrent scheduler refreshes + burst of worker 401 recovery requests
            tasks = [
                refresher.refresh_due_accounts(),
                refresher.refresh_due_accounts(),
            ]
            if tick_idx % 7 == 0:
                # Simulate 3 workers hitting 401 concurrently on the same stale token version
                outcomes_401 = await asyncio.gather(
                    refresher.recover_after_401(
                        "ring_acct_uncle_01", failed_token_version=current.token_version
                    ),
                    refresher.recover_after_401(
                        "ring_acct_uncle_01", failed_token_version=current.token_version
                    ),
                    refresher.recover_after_401(
                        "ring_acct_uncle_01", failed_token_version=current.token_version
                    ),
                )
                assert all(
                    o.status in (RefreshStatus.ROTATED, RefreshStatus.ALREADY_ROTATED)
                    for o in outcomes_401
                )
            await asyncio.gather(*tasks)

            # Verify stored access token is valid on Fake Ring API at every single 30m tick
            live_tok = await refresher.read_access_token("ring_acct_uncle_01")
            devices = await ring_client.list_devices(live_tok.access_token)
            assert len(devices) == 2

        final_tok = await refresher.read_access_token("ring_acct_uncle_01")
        assert fake_ring.reuse_violations == 0
        assert final_tok.auth_status == "ACTIVE"
        assert final_tok.token_version >= 13
    finally:
        await ring_client.aclose()
        await db.dispose()


async def test_envelope_encryption_key_rotation_and_invalid_grant_halt() -> None:
    k1 = generate_encryption_key_b64()
    k2 = generate_encryption_key_b64()
    cipher_v1 = TokenCipher.from_b64_keyring({"k1": k1}, primary_kid="k1")
    cipher_v2 = TokenCipher.from_b64_keyring({"k1": k1, "k2": k2}, primary_kid="k2")

    blob = cipher_v1.encrypt("secret_refresh_token", aad="acct_1")
    assert blob.kid == "k1"
    # Keyring with k2 primary transparently decrypts k1 blobs
    assert cipher_v2.decrypt(blob.ciphertext_b64, kid="k1", aad="acct_1") == "secret_refresh_token"
    # Wrong AAD (cross-account transplant attempt) fails authentication check!
    with pytest.raises(TokenCryptoError):
        cipher_v2.decrypt(blob.ciphertext_b64, kid="k1", aad="acct_2")

    # Verify external revocation marks account NEEDS_REAUTH and stops retrying Ring
    clock = SimulatedClock(start_ms=2_000_000_000)
    fake_ring = FakeRingPartnerServer(clock=clock)
    access0, refresh0 = fake_ring.seed_account("ring_acct_revoked")
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    ring_client = RingPartnerClient(
        http_client=httpx.AsyncClient(transport=fake_ring.as_httpx_transport()),
        base_backoff_sec=0.001,
    )
    auth_cfg = RingAuthConfig(
        client_id="cid",
        client_secret="csec",
        redirect_uri="https://example.com/cb",
    )
    refresher = RingTokenRefresher(
        db=db, cipher=cipher_v2, ring_client=ring_client, auth_config=auth_cfg, clock=clock
    )

    try:
        async with db.session() as session, session.begin():
            session.add(
                HomeRow(
                    home_id="h_rev",
                    display_name="Revoked Home",
                    created_at_ms=clock.now_ms(),
                    updated_at_ms=clock.now_ms(),
                )
            )
        await refresher.store_linked_account(
            ring_account_id="ring_acct_revoked",
            home_id="h_rev",
            token_response=OAuthTokenResponse(
                access_token=access0, refresh_token=refresh0, expires_in=3600
            ),
        )
        # Simulate user revoking app access in Ring app
        fake_ring.accounts["ring_acct_revoked"].revoked = True

        out1 = await refresher.refresh_account_locked("ring_acct_revoked", force=True)
        assert out1.status == RefreshStatus.REVOKED_NEEDS_REAUTH

        # Next call must NOT hammer Ring — immediately returns INACTIVE_ACCOUNT
        calls_before = fake_ring.refresh_calls
        out2 = await refresher.refresh_account_locked("ring_acct_revoked", force=True)
        assert out2.status == RefreshStatus.INACTIVE_ACCOUNT
        assert fake_ring.refresh_calls == calls_before

        async with db.session() as session:
            row = await session.get(RingAccountRow, "ring_acct_revoked")
            assert row is not None and row.auth_status == "NEEDS_REAUTH"
    finally:
        await ring_client.aclose()
        await db.dispose()
