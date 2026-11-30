"""HearthGuard FastAPI backend shell (Phase 0 health, HMAC webhook ingest, ADR-005 telemetry seam)."""

from hearthguard_backend.app import create_app

__all__ = ["create_app"]
