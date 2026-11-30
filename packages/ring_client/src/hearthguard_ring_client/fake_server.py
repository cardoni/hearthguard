"""In-process Fake Ring Partner API & OAuth Server for integration and 48h rotation soak tests.

Enforces strict OAuth 2.0 rotating refresh-token reuse revocation: if any client submits a
previously spent refresh token, the server revokes the entire account grant and increments
`reuse_violations` so race conditions fail tests deterministically.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass, field
from typing import Any

import cv2
import httpx
import numpy as np

from hearthguard_core.clock import Clock, SystemClock


def _make_jpeg_bytes(seed_val: int) -> bytes:
    img = np.full((64, 64, 3), seed_val % 255, dtype=np.uint8)
    cv2.putText(img, str(seed_val), (6, 36), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return bytes(buf.tobytes())


def sign_ring_webhook(payload: dict[str, Any], hmac_secret: str) -> tuple[bytes, str]:
    """Serialize payload deterministically and produce Ring `X-Signature: sha256=<hex>`."""
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sig = "sha256=" + hmac.new(hmac_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return raw, sig


@dataclass
class _AccountAuthState:
    ring_account_id: str
    active_access_token: str
    active_refresh_token: str
    access_expires_at_ms: int
    spent_refresh_tokens: set[str] = field(default_factory=set)
    revoked: bool = False
    integration_status: str = "completed"
    claimed_account_identifier: str | None = None
    claimed_nonce: str | None = None


class FakeRingPartnerServer:
    """ASGI-compatible mock Ring Partner API + OAuth server via `httpx.MockTransport`."""

    def __init__(self, *, clock: Clock | None = None, access_ttl_sec: int = 14400) -> None:
        self.clock: Clock = clock or SystemClock()
        self.access_ttl_sec = access_ttl_sec
        self.accounts: dict[str, _AccountAuthState] = {}
        self.valid_auth_codes: dict[str, str] = {"staging_code_ok": "ring_acct_demo_01"}
        self.valid_ring_initiated_codes: dict[str, str] = {
            "ring_oneway_code_ok": "ring_acct_oneway_01"
        }
        self.reuse_violations: int = 0
        self.refresh_calls: int = 0
        self.inject_429_remaining: int = 0
        self.snapshot_mode: str = "fresh"  # "fresh" | "stale" | "idle_404"
        self._snapshot_counter: int = 0
        self._stale_jpeg: bytes = _make_jpeg_bytes(10)
        self.history_events: dict[str, list[dict[str, Any]]] = {}
        self.open_whep_sessions: set[str] = set()
        self.enforce_waf_headers: bool = False

    def seed_account(self, ring_account_id: str) -> tuple[str, str]:
        access = f"at_{secrets.token_hex(8)}"
        refresh = f"rt_{secrets.token_hex(8)}"
        self.accounts[ring_account_id] = _AccountAuthState(
            ring_account_id=ring_account_id,
            active_access_token=access,
            active_refresh_token=refresh,
            access_expires_at_ms=self.clock.now_ms() + self.access_ttl_sec * 1000,
        )
        return access, refresh

    def _find_by_access_token(self, auth_header: str | None) -> _AccountAuthState | None:
        if not auth_header or not auth_header.startswith("Bearer "):
            return None
        tok = auth_header[len("Bearer ") :].strip()
        now_ms = self.clock.now_ms()
        for acct in self.accounts.values():
            if (
                not acct.revoked
                and acct.active_access_token == tok
                and now_ms < acct.access_expires_at_ms
            ):
                return acct
        return None

    def as_httpx_transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle_request)

    def _handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path

        if self.inject_429_remaining > 0 and not path.endswith("/oauth/token"):
            self.inject_429_remaining -= 1
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "rate_limited"})

        if path.endswith("/oauth/token") and request.method == "POST":
            return self._handle_oauth_token(request)

        acct = self._find_by_access_token(request.headers.get("Authorization"))
        if acct is None:
            return httpx.Response(401, json={"error": "invalid_token"})

        if path == "/v1/users/me" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "type": "users",
                        "id": acct.ring_account_id,
                        "attributes": {},
                    }
                },
            )

        if path == "/v1/accounts/me/app-integrations":
            try:
                body = json.loads(request.content.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return httpx.Response(400, json={"error": "invalid_json"})
            if not isinstance(body, dict):
                return httpx.Response(400, json={"error": "invalid_body"})
            if request.method == "POST":
                acct_ident = str(body.get("account_identifier") or "").strip()
                nonce_val = str(body.get("nonce") or "").strip()
                if not acct_ident or not nonce_val:
                    return httpx.Response(400, json={"error": "missing_required_fields"})
                if acct.integration_status in ("awaiting", "completed"):
                    return httpx.Response(409, json={"error": "already_initialized"})
                acct.claimed_account_identifier = acct_ident
                acct.claimed_nonce = nonce_val
                acct.integration_status = "awaiting"
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "type": "app_integrations",
                            "id": acct.ring_account_id,
                            "attributes": {"status": "awaiting"},
                        }
                    },
                )
            if request.method == "PATCH":
                desired = str(body.get("status") or "").strip().lower()
                if desired != "completed":
                    return httpx.Response(400, json={"error": "invalid_status"})
                if acct.integration_status == "pending":
                    return httpx.Response(409, json={"error": "not_initialized"})
                acct.integration_status = "completed"
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "type": "app_integrations",
                            "id": acct.ring_account_id,
                            "attributes": {"status": "completed"},
                        }
                    },
                )

        if path == "/v1/devices" and request.method == "GET":
            if acct.integration_status == "pending":
                return httpx.Response(200, json={"data": [], "included": []})
            return httpx.Response(200, json=self._devices_payload())

        if getattr(self, "enforce_waf_headers", False):
            ua = request.headers.get("User-Agent", "")
            hwid = request.headers.get("Hardware_Id", "")
            if not ua or "/" not in ua or len(hwid) < 32:
                return httpx.Response(406, json={"error": "waf_blocked_missing_headers"})

        if path == "/v1/download" and request.method == "GET":
            self._snapshot_counter += 1
            return httpx.Response(
                200,
                content=_make_jpeg_bytes(self._snapshot_counter + 40),
                headers={"Content-Type": "image/jpeg"},
            )

        if path.startswith("/v1/history/devices/") and path.endswith("/events"):
            if "since_ms" in request.url.params:
                return httpx.Response(400, json={"error": "unsupported_query_param_since_ms"})
            dev_id = path.split("/")[4]
            return httpx.Response(200, json={"data": self.history_events.get(dev_id, [])})

        if path.endswith("/media/image/download") and request.method == "POST":
            try:
                req_json = json.loads(request.content.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                req_json = {}
            req_ts = int(req_json.get("timestamp") or 0)
            comps = req_json.get("components")
            if comps is not None and (
                not isinstance(comps, list)
                or any(not isinstance(c, dict) or "component_id" not in c for c in comps)
            ):
                return httpx.Response(400, json={"error": "invalid_components_schema"})
            if self.snapshot_mode == "idle_404":
                return httpx.Response(404, json={"error": "no_recording_at_timestamp"})
            if self.snapshot_mode == "history_only":
                dev_id = path.split("/")[3]
                evs = self.history_events.get(dev_id, [])
                matched = any(
                    int((e.get("attributes") or {}).get("start") or 0)
                    <= req_ts
                    <= int((e.get("attributes") or {}).get("end") or 0)
                    for e in evs
                )
                if not matched:
                    return httpx.Response(404, json={"error": "no_recording_at_now"})
                return httpx.Response(
                    303,
                    headers={
                        "Location": "/v1/download?security_token=tok_hist&req_type=image_download"
                    },
                )
            if self.snapshot_mode == "redirect_303":
                return httpx.Response(
                    303,
                    headers={
                        "Location": "/v1/download?security_token=tok_303&req_type=image_download"
                    },
                )
            if self.snapshot_mode == "stale":
                return httpx.Response(
                    200, content=self._stale_jpeg, headers={"Content-Type": "image/jpeg"}
                )
            self._snapshot_counter += 1
            return httpx.Response(
                200,
                content=_make_jpeg_bytes(self._snapshot_counter),
                headers={"Content-Type": "image/jpeg"},
            )

        if "/media/streaming/whep/sessions" in path:
            if request.method == "POST":
                offer = request.content.decode("utf-8", errors="ignore")
                if "m=audio" in offer.lower():
                    return httpx.Response(400, text="Unexpected audio track")
                sid = f"whep_{secrets.token_hex(4)}"
                self.open_whep_sessions.add(sid)
                return httpx.Response(
                    201,
                    text="v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=sendonly\r\n",
                    headers={"Location": f"{path}/{sid}", "Content-Type": "application/sdp"},
                )
            if request.method == "DELETE":
                sid = path.rsplit("/", 1)[-1]
                self.open_whep_sessions.discard(sid)
                return httpx.Response(204)

        return httpx.Response(404, json={"error": f"unhandled path {path}"})

    def _handle_oauth_token(self, request: httpx.Request) -> httpx.Response:
        from urllib.parse import parse_qs

        form = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
        grant_type = form.get("grant_type")

        if grant_type == "authorization_code":
            code = form.get("code", "")
            if code in self.valid_ring_initiated_codes:
                if not form.get("client_id") or not form.get("client_secret"):
                    return httpx.Response(401, json={"error": "invalid_client"})
                oneway_acct_id = self.valid_ring_initiated_codes.pop(code)
                prev_status = (
                    self.accounts[oneway_acct_id].integration_status
                    if oneway_acct_id in self.accounts
                    else "pending"
                )
                access, refresh = self.seed_account(oneway_acct_id)
                self.accounts[oneway_acct_id].integration_status = prev_status
                return httpx.Response(
                    200,
                    json={
                        "access_token": access,
                        "refresh_token": refresh,
                        "expires_in": self.access_ttl_sec,
                        "token_type": "Bearer",
                        "scope": "devices:read events:read media:read",
                    },
                )
            acct_id = self.valid_auth_codes.get(code)
            if acct_id is None or not form.get("code_verifier"):
                return httpx.Response(400, json={"error": "invalid_grant"})
            access, refresh = self.seed_account(acct_id)
            return httpx.Response(
                200,
                json={
                    "access_token": access,
                    "refresh_token": refresh,
                    "expires_in": self.access_ttl_sec,
                    "token_type": "Bearer",
                    "scope": "devices:read events:read media:read",
                    "ring_account_id": acct_id,
                },
            )

        if grant_type == "refresh_token":
            self.refresh_calls += 1
            rt = form.get("refresh_token", "")
            for acct in self.accounts.values():
                # Strict reuse detection: presenting ANY spent refresh token revokes the grant!
                if rt in acct.spent_refresh_tokens:
                    acct.revoked = True
                    self.reuse_violations += 1
                    return httpx.Response(
                        400,
                        json={
                            "error": "invalid_grant",
                            "error_description": "refresh token reuse detected",
                        },
                    )
                if acct.active_refresh_token == rt:
                    if acct.revoked:
                        return httpx.Response(400, json={"error": "invalid_grant"})
                    acct.spent_refresh_tokens.add(rt)
                    acct.active_access_token = f"at_{secrets.token_hex(8)}"
                    acct.active_refresh_token = f"rt_{secrets.token_hex(8)}"
                    acct.access_expires_at_ms = self.clock.now_ms() + self.access_ttl_sec * 1000
                    return httpx.Response(
                        200,
                        json={
                            "access_token": acct.active_access_token,
                            "refresh_token": acct.active_refresh_token,
                            "expires_in": self.access_ttl_sec,
                            "token_type": "Bearer",
                            "scope": "devices:read events:read media:read",
                            "ring_account_id": acct.ring_account_id,
                        },
                    )
            return httpx.Response(400, json={"error": "invalid_grant"})

        return httpx.Response(400, json={"error": "unsupported_grant_type"})

    @staticmethod
    def _devices_payload() -> dict[str, Any]:
        return {
            "data": [
                {
                    "id": "ring_cam_living_01",
                    "type": "device",
                    "attributes": {"name": "Living Room Indoor Cam"},
                    "relationships": {
                        "status": {"data": {"type": "status", "id": "st_1"}},
                        "configurations": {"data": {"type": "configurations", "id": "cfg_1"}},
                    },
                },
                {
                    "id": "ring_cam_hall_batt_02",
                    "type": "device",
                    "attributes": {"name": "Hallway Battery Cam"},
                    "relationships": {
                        "status": {"data": {"type": "status", "id": "st_2"}},
                        "configurations": {"data": {"type": "configurations", "id": "cfg_2"}},
                    },
                },
            ],
            "included": [
                {
                    "type": "status",
                    "id": "st_1",
                    "attributes": {
                        "power_source": "wired",
                        "online_status": "online",
                        "has_active_plan": True,
                    },
                },
                {
                    "type": "configurations",
                    "id": "cfg_1",
                    "attributes": {"motion_detection_enabled": True, "recording_enabled": True},
                },
                {
                    "type": "status",
                    "id": "st_2",
                    "attributes": {
                        "power_source": "battery",
                        "online_status": "online",
                        "has_active_plan": True,
                    },
                },
                {
                    "type": "configurations",
                    "id": "cfg_2",
                    "attributes": {"motion_detection_enabled": False, "recording_enabled": True},
                },
            ],
        }
