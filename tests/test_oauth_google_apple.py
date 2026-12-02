"""Comprehensive tests for Google & Apple OIDC Sign-In with existing-user email matching."""

from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient

from hearthguard_backend.app import create_app
from hearthguard_backend.oauth_auth import OAuthConfig, sanitize_next_path
from hearthguard_core.clock import SimulatedClock
from hearthguard_core.db.session import DatabaseManager


def _generate_rsa_jwk(kid: str) -> tuple[Any, dict[str, Any]]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk_dict = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = kid
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "RS256"
    return private_key, jwk_dict


def _generate_ec_pem_and_jwk(kid: str) -> tuple[str, Any, dict[str, Any]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    jwk_dict = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key()))
    jwk_dict["kid"] = kid
    jwk_dict["use"] = "sig"
    jwk_dict["alg"] = "ES256"
    return pem, private_key, jwk_dict


def _build_test_oauth_harness(
    tmp_path: Any,
    *,
    bootstrap_admins: tuple[str, ...] = ("owner@example.com",),
) -> dict[str, Any]:
    google_priv, google_jwk = _generate_rsa_jwk("google-kid-1")
    apple_idp_priv, apple_idp_jwk = _generate_rsa_jwk("apple-kid-1")
    apple_client_pem, apple_client_priv, _ = _generate_ec_pem_and_jwk("apple-app-key-1")

    next_token_response: dict[str, Any] = {}
    captured_token_requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://www.googleapis.com/oauth2/v3/certs":
            return httpx.Response(200, json={"keys": [google_jwk]})
        if url == "https://appleid.apple.com/auth/keys":
            return httpx.Response(200, json={"keys": [apple_idp_jwk]})
        if url in ("https://oauth2.googleapis.com/token", "https://appleid.apple.com/auth/token"):
            form_parsed = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
            captured_token_requests.append({"url": url, "form": form_parsed})
            return httpx.Response(200, json=dict(next_token_response))
        return httpx.Response(404, json={"error": "not_found"})

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    db = DatabaseManager(f"sqlite+aiosqlite:///{tmp_path / 'oauth_test.db'}")
    now_ms = int(time.time() * 1000)
    clock = SimulatedClock(now_ms)
    oauth_cfg = OAuthConfig(
        google_client_id="google-client-id.apps.googleusercontent.com",
        google_client_secret="google-client-secret-test",
        apple_client_id="com.hearthguard.test.web",
        apple_team_id="TEAM123456",
        apple_key_id="KEY1234567",
        apple_private_key_pem=apple_client_pem,
        session_signing_secret="test-session-signing-secret-32bytes-min",
        bootstrap_admin_emails=bootstrap_admins,
        allow_signup=False,
    )
    app = create_app(
        db=db,
        clock=clock,
        admin_api_key="test-admin-key",
        internal_api_key="test-internal-key",
        oauth_config=oauth_cfg,
        oauth_http_client=mock_http,
        enable_background_tasks=False,
    )
    return {
        "app": app,
        "clock": clock,
        "google_priv": google_priv,
        "apple_idp_priv": apple_idp_priv,
        "apple_client_pub": apple_client_priv.public_key(),
        "oauth_cfg": oauth_cfg,
        "next_token_response": next_token_response,
        "captured_token_requests": captured_token_requests,
    }


def _sign_google_id_token(
    priv_key: Any,
    *,
    aud: str,
    sub: str,
    email: str,
    nonce: str | None = None,
    email_verified: bool = True,
    name: str = "Family Member",
) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": "https://accounts.google.com",
        "aud": aud,
        "sub": sub,
        "email": email,
        "email_verified": email_verified,
        "name": name,
        "iat": now,
        "exp": now + 600,
    }
    if nonce is not None:
        payload["nonce"] = nonce
    return str(jwt.encode(payload, priv_key, algorithm="RS256", headers={"kid": "google-kid-1"}))


def _sign_apple_id_token(
    priv_key: Any,
    *,
    aud: str,
    sub: str,
    email: str | None = None,
    nonce: str | None = None,
    email_verified: Any = "true",
) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": "https://appleid.apple.com",
        "aud": aud,
        "sub": sub,
        "iat": now,
        "exp": now + 600,
    }
    if email is not None:
        payload["email"] = email
        payload["email_verified"] = email_verified
    if nonce is not None:
        payload["nonce"] = nonce
    return str(jwt.encode(payload, priv_key, algorithm="RS256", headers={"kid": "apple-kid-1"}))


def test_sanitize_next_path_blocks_open_redirects() -> None:
    assert sanitize_next_path("/trends") == "/trends"
    assert sanitize_next_path("/care?tab=family") == "/care?tab=family"
    assert sanitize_next_path("https://evil.example/phish") == "/dashboard"
    assert sanitize_next_path("//evil.example/phish") == "/dashboard"
    assert sanitize_next_path("/\\evil.example") == "/dashboard"
    assert sanitize_next_path(None) == "/dashboard"


def test_google_oauth_matches_existing_family_user_and_blocks_unknown_emails(
    tmp_path: Any,
) -> None:
    h = _build_test_oauth_harness(tmp_path)
    admin_hdr = {"Authorization": "Bearer test-admin-key"}
    redirect_uri = "https://hearthguard.example/api/auth/oauth/callback/google"

    with TestClient(h["app"]) as client:
        # 1) Provider status is public & signup is disabled
        prov = client.get("/v1/auth/oauth/providers")
        assert prov.status_code == 200
        assert prov.json() == {
            "google": {"enabled": True, "label": "Google"},
            "apple": {"enabled": True, "label": "Apple"},
            "signup_enabled": False,
        }

        # 2) Provision a home & pre-authorize one family member email
        home_resp = client.post(
            "/v1/homes",
            headers=admin_hdr,
            json={"home_id": "home_oak", "display_name": "Oak Residence"},
        )
        assert home_resp.status_code == 201

        add_user = client.post(
            "/v1/homes/home_oak/users",
            headers=admin_hdr,
            json={
                "email": "Family.Member@Example.com",
                "display_name": "Alex Family",
                "role": "family_admin",
            },
        )
        assert add_user.status_code == 201
        created_user = add_user.json()["user"]
        assert created_user["email"] == "family.member@example.com"
        assert created_user["google_linked"] is False

        # 3) Start Google OAuth flow
        start = client.post(
            "/v1/auth/oauth/google/start",
            json={"redirect_uri": redirect_uri, "next_path": "/trends"},
        )
        assert start.status_code == 200
        auth_url = start.json()["authorization_url"]
        state = start.json()["state"]
        qs = parse_qs(urlparse(auth_url).query)
        assert qs["client_id"] == [h["oauth_cfg"].google_client_id]
        assert qs["code_challenge_method"] == ["S256"]
        nonce = qs["nonce"][0]

        # 4) Complete Google callback with verified matching email (mixed case)
        h["next_token_response"].clear()
        h["next_token_response"]["id_token"] = _sign_google_id_token(
            h["google_priv"],
            aud=h["oauth_cfg"].google_client_id,
            sub="google-sub-alex-123",
            email="FAMILY.MEMBER@example.com",
            nonce=nonce,
        )
        cb = client.post(
            "/v1/auth/oauth/google/callback",
            json={"code": "auth-code-1", "state": state, "redirect_uri": redirect_uri},
        )
        assert cb.status_code == 200
        cb_data = cb.json()
        assert cb_data["next_path"] == "/trends"
        assert cb_data["provider"] == "google"
        assert cb_data["user"]["google_linked"] is True
        handoff_code = cb_data["handoff_code"]

        # Replaying the same OAuth state must fail
        replay_state = client.post(
            "/v1/auth/oauth/google/callback",
            json={"code": "auth-code-1", "state": state, "redirect_uri": redirect_uri},
        )
        assert replay_state.status_code == 400

        # 5) Redeem single-use handoff code for `hg_sess_...` session token
        done = client.post("/v1/auth/oauth/complete", json={"code": handoff_code})
        assert done.status_code == 200
        sess_token = done.json()["access_token"]
        assert sess_token.startswith("hg_sess_")

        # Replaying the handoff code must fail
        replay_handoff = client.post("/v1/auth/oauth/complete", json={"code": handoff_code})
        assert replay_handoff.status_code == 400

        # 6) Validate `/v1/auth/session` works with the issued OAuth session token
        me = client.get("/v1/auth/session", headers={"Authorization": f"Bearer {sess_token}"})
        assert me.status_code == 200
        assert me.json()["principal"]["role"] == "family_admin"
        assert me.json()["principal"]["email"] == "family.member@example.com"
        assert me.json()["principal"]["auth_provider"] == "google"
        assert [home["home_id"] for home in me.json()["homes"]] == ["home_oak"]

        # 7) Unknown email must be rejected (403) with zero account creation
        start2 = client.post(
            "/v1/auth/oauth/google/start",
            json={"redirect_uri": redirect_uri, "next_path": "/dashboard"},
        )
        qs2 = parse_qs(urlparse(start2.json()["authorization_url"]).query)
        h["next_token_response"].clear()
        h["next_token_response"]["id_token"] = _sign_google_id_token(
            h["google_priv"],
            aud=h["oauth_cfg"].google_client_id,
            sub="google-sub-stranger-999",
            email="stranger@example.com",
            nonce=qs2["nonce"][0],
        )
        rejected = client.post(
            "/v1/auth/oauth/google/callback",
            json={
                "code": "auth-code-2",
                "state": start2.json()["state"],
                "redirect_uri": redirect_uri,
            },
        )
        assert rejected.status_code == 403
        assert "No HearthGuard account is registered" in rejected.json()["detail"]

        # 8) Disabling the user immediately invalidates their active session token
        disable = client.post(
            "/v1/homes/home_oak/users",
            headers=admin_hdr,
            json={
                "email": "family.member@example.com",
                "display_name": "Alex Family",
                "role": "family_admin",
                "enabled": False,
            },
        )
        assert disable.status_code == 201
        revoked_me = client.get(
            "/v1/auth/session", headers={"Authorization": f"Bearer {sess_token}"}
        )
        assert revoked_me.status_code == 401


def test_apple_oauth_es256_client_secret_bootstrap_admin_and_repeat_sub_match(
    tmp_path: Any,
) -> None:
    h = _build_test_oauth_harness(tmp_path, bootstrap_admins=("owner@example.com",))
    redirect_uri = "https://hearthguard.example/api/auth/oauth/callback/apple"

    with TestClient(h["app"]) as client:
        # 1) Start Apple Sign-In flow
        start = client.post(
            "/v1/auth/oauth/apple/start",
            json={"redirect_uri": redirect_uri, "next_path": "/care"},
        )
        assert start.status_code == 200
        auth_url = start.json()["authorization_url"]
        state = start.json()["state"]
        qs = parse_qs(urlparse(auth_url).query)
        assert qs["response_mode"] == ["form_post"]
        assert qs["client_id"] == ["com.hearthguard.test.web"]
        nonce = qs["nonce"][0]

        # 2) Apple callback for bootstrapped owner email (string "true" email_verified)
        h["next_token_response"].clear()
        h["next_token_response"]["id_token"] = _sign_apple_id_token(
            h["apple_idp_priv"],
            aud=h["oauth_cfg"].apple_client_id,
            sub="001234.apple.owner.sub",
            email="owner@example.com",
            email_verified="true",
            nonce=nonce,
        )
        cb = client.post(
            "/v1/auth/oauth/apple/callback",
            json={
                "code": "apple-auth-code-1",
                "state": state,
                "redirect_uri": redirect_uri,
                "user_json": json.dumps({"name": {"firstName": "Pat", "lastName": "Owner"}}),
            },
        )
        assert cb.status_code == 200
        assert cb.json()["user"]["role"] == "super_admin"
        assert cb.json()["user"]["apple_linked"] is True

        # Verify dynamically generated Apple ES256 client_secret sent to Apple token endpoint
        assert len(h["captured_token_requests"]) == 1
        sent_secret = h["captured_token_requests"][0]["form"]["client_secret"]
        decoded_secret = jwt.decode(
            sent_secret,
            key=h["apple_client_pub"],
            algorithms=["ES256"],
            audience="https://appleid.apple.com",
            issuer="TEAM123456",
        )
        assert decoded_secret["sub"] == "com.hearthguard.test.web"

        # 3) Redeem handoff code -> super_admin can call `/v1/admin/users` without admin key
        done = client.post("/v1/auth/oauth/complete", json={"code": cb.json()["handoff_code"]})
        assert done.status_code == 200
        owner_token = done.json()["access_token"]

        admin_list = client.get(
            "/v1/admin/users",
            headers={"Authorization": f"Bearer {owner_token}"},
        )
        assert admin_list.status_code == 200
        assert any(u["email"] == "owner@example.com" for u in admin_list.json()["users"])

        # 4) Repeat Apple sign-in via direct ID-token exchange matching `apple_sub` with no email claim
        repeat_id_token = _sign_apple_id_token(
            h["apple_idp_priv"],
            aud=h["oauth_cfg"].apple_client_id,
            sub="001234.apple.owner.sub",
            email=None,
        )
        ex = client.post(
            "/v1/auth/oauth/exchange",
            json={"provider": "apple", "id_token": repeat_id_token},
        )
        assert ex.status_code == 200
        assert ex.json()["user"]["email"] == "owner@example.com"


def test_forged_id_token_and_privilege_escalation_are_blocked(tmp_path: Any) -> None:
    h = _build_test_oauth_harness(tmp_path, bootstrap_admins=("owner@example.com",))
    admin_hdr = {"Authorization": "Bearer test-admin-key"}

    with TestClient(h["app"]) as client:
        # 1) Forged ID token signed by attacker key must fail verification (401)
        attacker_priv, _ = _generate_rsa_jwk("google-kid-1")
        forged = _sign_google_id_token(
            attacker_priv,
            aud=h["oauth_cfg"].google_client_id,
            sub="attacker-sub",
            email="owner@example.com",
        )
        resp = client.post(
            "/v1/auth/oauth/exchange",
            json={"provider": "google", "id_token": forged},
        )
        assert resp.status_code == 401

        # 2) Home family_admin cannot overwrite super_admin email via /v1/homes/{id}/users
        client.post(
            "/v1/homes",
            headers=admin_hdr,
            json={"home_id": "home_alpha", "display_name": "Alpha"},
        )
        tok_resp = client.post(
            "/v1/homes/home_alpha/tokens",
            headers=admin_hdr,
            json={"role": "family_admin", "label": "Alpha Admin", "ttl_days": 30},
        )
        assert tok_resp.status_code == 201
        alpha_token = tok_resp.json()["token"]

        # Trigger bootstrap of owner@example.com
        client.get("/v1/admin/users", headers=admin_hdr)

        escalate = client.post(
            "/v1/homes/home_alpha/users",
            headers={"Authorization": f"Bearer {alpha_token}"},
            json={
                "email": "owner@example.com",
                "display_name": "Takeover Attempt",
                "role": "family_admin",
            },
        )
        assert escalate.status_code == 403
