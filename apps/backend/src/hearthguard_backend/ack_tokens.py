"""HMAC-SHA256 signed expiring ack tokens (POST-only mutation protection).

Critical safety invariant: SMS carriers and iOS/Android link previews automatically issue
HTTP GET/HEAD requests against URLs in text messages. Ack tokens ONLY authorize reading
the incident view on GET; mutating incident state strictly requires an explicit POST.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass


class AckTokenError(ValueError):
    """Raised when an incident ack token is malformed, forged, or expired."""


@dataclass(frozen=True)
class AckTokenClaims:
    incident_id: str
    contact_id: str
    contact_name: str
    exp_ms: int
    jti: str


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(val: str) -> bytes:
    padding = "=" * (-len(val) % 4)
    return base64.urlsafe_b64decode((val + padding).encode("ascii"))


class AckTokenSigner:
    """Signs and verifies time-bound incident ack links in constant time."""

    def __init__(self, secret: str, *, default_ttl_sec: float = 86_400.0) -> None:
        if not secret:
            raise AckTokenError("AckTokenSigner requires a non-empty signing secret")
        self._secret = secret.encode("utf-8")
        self._default_ttl_ms = round(default_ttl_sec * 1000)

    def sign(
        self,
        *,
        incident_id: str,
        contact_id: str,
        contact_name: str,
        now_ms: int,
        ttl_sec: float | None = None,
    ) -> str:
        ttl_ms = round(ttl_sec * 1000) if ttl_sec is not None else self._default_ttl_ms
        payload = {
            "inc": incident_id,
            "cid": contact_id,
            "cname": contact_name,
            "exp": now_ms + ttl_ms,
            "jti": secrets.token_hex(8),
        }
        body_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        sig = hmac.new(self._secret, body_b64.encode("ascii"), hashlib.sha256).digest()
        return f"{body_b64}.{_b64url_encode(sig)}"

    def verify(self, token: str, *, now_ms: int) -> AckTokenClaims:
        if "." not in token:
            raise AckTokenError("Malformed ack token")
        body_b64, sig_b64 = token.split(".", 1)
        expected_sig = _b64url_encode(
            hmac.new(self._secret, body_b64.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(sig_b64, expected_sig):
            raise AckTokenError("Invalid ack token signature")

        try:
            payload = json.loads(_b64url_decode(body_b64).decode("utf-8"))
        except Exception as exc:
            raise AckTokenError("Corrupt ack token payload") from exc

        exp_ms = int(payload.get("exp", 0))
        if now_ms > exp_ms:
            raise AckTokenError("Ack token has expired")

        return AckTokenClaims(
            incident_id=str(payload["inc"]),
            contact_id=str(payload["cid"]),
            contact_name=str(payload.get("cname") or "Contact"),
            exp_ms=exp_ms,
            jti=str(payload.get("jti") or ""),
        )
