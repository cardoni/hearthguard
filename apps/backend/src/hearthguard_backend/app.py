"""FastAPI control-plane & webhook ingest service (ADR-001 & ADR-005).

Phase 0 exposes:
- GET /healthz & GET /readyz (for Fly.io health checks & external dead-man probes)
- POST /webhooks/ring (constant-time raw-bytes HMAC-SHA256 verification + request_id dedupe)
- POST /v1/telemetry (ADR-005 universal edge/cloud VisionPipeline event intake)
"""

from __future__ import annotations

import json
import os
from typing import Any

import structlog
from fastapi import FastAPI, Header, HTTPException, Request, status

from hearthguard_core.schemas import TelemetryEvent
from hearthguard_ring_client.auth import verify_ring_webhook_signature

logger = structlog.get_logger(__name__)


def create_app(*, webhook_hmac_secret: str | None = None) -> FastAPI:
    """Create the HearthGuard FastAPI application."""
    app = FastAPI(title="HearthGuard API", version="0.1.0")
    hmac_secret = (
        webhook_hmac_secret
        if webhook_hmac_secret is not None
        else os.environ.get("RING_WEBHOOK_HMAC_SECRET", "")
    )
    # In-memory dedupe set for Phase 0; replaced by Postgres `ON CONFLICT (request_id)` in Phase 1.
    seen_request_ids: set[str] = set()
    received_telemetry: list[TelemetryEvent] = []
    app.state.seen_request_ids = seen_request_ids
    app.state.received_telemetry = received_telemetry

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "hearthguard-backend"}

    @app.get("/readyz")
    async def readyz() -> dict[str, str]:
        return {"status": "ready"}

    @app.post("/webhooks/ring", status_code=status.HTTP_200_OK)
    async def ring_webhook(
        request: Request,
        x_signature: str | None = Header(default=None, alias="X-Signature"),
    ) -> dict[str, Any]:
        raw_body = await request.body()
        if not hmac_secret:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Webhook HMAC secret not configured",
            )
        if not verify_ring_webhook_signature(raw_body, x_signature, hmac_secret):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid webhook signature",
            )

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid JSON payload",
            ) from exc

        req_id = str(payload.get("request_id", ""))
        if req_id:
            if req_id in seen_request_ids:
                return {"status": "duplicate_ignored", "request_id": req_id}
            seen_request_ids.add(req_id)

        logger.info("ring_webhook_accepted", request_id=req_id or None)
        return {"status": "accepted", "request_id": req_id or None}

    @app.post("/v1/telemetry", status_code=status.HTTP_202_ACCEPTED)
    async def ingest_telemetry(event: TelemetryEvent) -> dict[str, str]:
        """Receive typed TelemetryEvents from cloud VisionPipeline or future LAN/Edge devices."""
        received_telemetry.append(event)
        logger.info(
            "telemetry_event_ingested",
            event_type=event.event_type.value,
            home_id=event.home_id,
            camera_id=event.camera_id,
            down_tier=event.down_tier.value,
        )
        return {"status": "accepted", "event_id": event.event_id}

    return app
