"""Authenticated AES-256-GCM envelope encryption for Ring OAuth tokens with `kid` key rotation."""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class TokenCryptoError(RuntimeError):
    """Raised when token encryption/decryption fails or authentication tag is invalid."""


@dataclass(frozen=True)
class EncryptedBlob:
    """Versioned encrypted token payload bound to a key ID (`kid`)."""

    kid: str
    ciphertext_b64: str


def generate_encryption_key_b64() -> str:
    """Generate a fresh 256-bit random AES-GCM key encoded as base64."""
    return base64.b64encode(os.urandom(32)).decode("ascii")


class TokenCipher:
    """AES-256-GCM key-ring cipher supporting zero-downtime key rotation via `kid`.

    Binds `aad` (associated authenticated data, e.g. `ring_account_id`) so encrypted tokens
    cannot be transplanted between accounts even if a database row is tampered with.
    """

    NONCE_BYTES = 12

    def __init__(self, keys_by_kid: dict[str, bytes], *, primary_kid: str) -> None:
        if not keys_by_kid:
            raise TokenCryptoError("TokenCipher requires at least one 32-byte key")
        if primary_kid not in keys_by_kid:
            raise TokenCryptoError(f"primary_kid '{primary_kid}' not found in keyring")
        for kid, key_bytes in keys_by_kid.items():
            if len(key_bytes) != 32:
                raise TokenCryptoError(f"Key '{kid}' must be exactly 32 bytes (AES-256)")
        self._keys = dict(keys_by_kid)
        self._primary_kid = primary_kid

    @property
    def primary_kid(self) -> str:
        return self._primary_kid

    @classmethod
    def from_b64_keyring(
        cls,
        keyring_b64: dict[str, str],
        *,
        primary_kid: str | None = None,
    ) -> TokenCipher:
        decoded: dict[str, bytes] = {}
        for kid, b64_val in keyring_b64.items():
            try:
                decoded[kid] = base64.b64decode(b64_val.encode("ascii"), validate=True)
            except Exception as exc:
                raise TokenCryptoError(f"Invalid base64 key for kid '{kid}'") from exc
        chosen_primary = primary_kid or next(iter(decoded))
        return cls(decoded, primary_kid=chosen_primary)

    @classmethod
    def from_env(
        cls,
        *,
        keys_env: str = "HEARTHGUARD_TOKEN_ENCRYPTION_KEYS",
        primary_kid_env: str = "HEARTHGUARD_TOKEN_PRIMARY_KID",
    ) -> TokenCipher:
        """Load keyring from JSON env var `{"k1":"<b64>"}` or raw single base64 key."""
        raw = os.environ.get(keys_env, "").strip()
        if not raw:
            raise TokenCryptoError(f"Environment variable {keys_env} is not configured")
        if raw.startswith("{"):
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise TokenCryptoError(f"{keys_env} JSON must be an object mapping kid -> b64 key")
            keyring = {str(k): str(v) for k, v in parsed.items()}
            primary = os.environ.get(primary_kid_env, "").strip() or None
            return cls.from_b64_keyring(keyring, primary_kid=primary)
        return cls.from_b64_keyring({"k1": raw}, primary_kid="k1")

    def encrypt(self, plaintext: str, *, aad: str) -> EncryptedBlob:
        if not plaintext:
            raise TokenCryptoError("Cannot encrypt empty token")
        key = self._keys[self._primary_kid]
        nonce = os.urandom(self.NONCE_BYTES)
        ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
        blob = base64.b64encode(nonce + ct).decode("ascii")
        return EncryptedBlob(kid=self._primary_kid, ciphertext_b64=blob)

    def decrypt(self, ciphertext_b64: str, *, kid: str, aad: str) -> str:
        key = self._keys.get(kid)
        if key is None:
            raise TokenCryptoError(f"Unknown decryption key id '{kid}'")
        try:
            raw = base64.b64decode(ciphertext_b64.encode("ascii"), validate=True)
            if len(raw) <= self.NONCE_BYTES:
                raise TokenCryptoError("Ciphertext blob truncated")
            nonce = raw[: self.NONCE_BYTES]
            ct = raw[self.NONCE_BYTES :]
            pt = AESGCM(key).decrypt(nonce, ct, aad.encode("utf-8"))
            return pt.decode("utf-8")
        except (InvalidTag, ValueError, UnicodeDecodeError) as exc:
            raise TokenCryptoError("Token decryption failed authentication check") from exc
