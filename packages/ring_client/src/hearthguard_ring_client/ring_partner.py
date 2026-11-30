"""Typed async Ring Partner API client (`https://api.amazonvision.com`, JSON:API).

Every unverified §3 Ring Partner API detail (RTSPS auth header vs query param, video/download
body schema, session caps, image/download idle freshness, staging webhook behavior) is isolated
here with explicit `TODO(verify)` markers so zero assumptions leak into business logic.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import httpx
import structlog
from pydantic import BaseModel, Field

from hearthguard_core.schemas import PowerSource
from hearthguard_ring_client.auth import (
    OAuthTokenResponse,
    RingAuthConfig,
    RingAuthError,
    RingRefreshGrantRevokedError,
    RingUnauthorizedError,
)
from hearthguard_ring_client.source import VideoOnlyViolationError

logger = structlog.get_logger(__name__)


class RtspsAuthStrategy(StrEnum):
    """Pluggable RTSPS auth mode pending Phase 1 staging probe verification."""

    # TODO(verify): Confirm whether rtsps://video.rtsp.amazonvision.com:322 expects
    # RTSP Authorization: Bearer header, token query parameter, or Basic auth.
    BEARER_HEADER = "bearer_header"
    QUERY_TOKEN = "query_token"
    BASIC_AUTH = "basic_auth"


class DiscoveredCamera(BaseModel):
    """Normalized camera descriptor from GET /v1/devices?include=..."""

    device_id: str
    name: str
    power_source: PowerSource = PowerSource.UNKNOWN
    online_status: str = "online"
    has_active_plan: bool = False
    motion_events_enabled: bool = True
    recording_access_enabled: bool = True
    component_ids: list[str] = Field(default_factory=list)
    onboarding_warnings: list[str] = Field(default_factory=list)


class RingHistoryEvent(BaseModel):
    """Normalized device history event from GET /v1/history/devices/{id}/events."""

    event_id: str
    device_id: str
    event_type: str
    sub_type: str = "motion"
    timestamp_ms: int
    component_ids: list[str] = Field(default_factory=list)


class WhepSession(BaseModel):
    """Active WHEP WebRTC egress session handle."""

    session_url: str
    answer_sdp: str
    device_id: str
    component_id: str | None = None


def assert_sdp_video_only(sdp: str) -> None:
    """Enforce CA Penal Code §632: reject any SDP offer containing an audio media section."""
    for raw_line in sdp.splitlines():
        if raw_line.strip().lower().startswith("m=audio"):
            raise VideoOnlyViolationError(
                "WHEP SDP offer includes an `m=audio` media line; HearthGuard is strictly video-only."
            )


@dataclass
class StreamBudgetManager:
    """Enforces per-home concurrent stream caps and proactive reconnect budgets."""

    max_concurrent_streams_per_home: int = 2
    # TODO(verify): Confirm empirical Ring RTSPS/WHEP max session duration in Phase 1 soak test.
    max_session_sec: float = 300.0
    reconnect_lead_sec: float = 15.0
    daily_stream_minutes_cap_per_home: float = 180.0
    active_streams_by_home: dict[str, int] = field(default_factory=dict)

    def can_open_stream(self, home_id: str) -> bool:
        return self.active_streams_by_home.get(home_id, 0) < self.max_concurrent_streams_per_home

    def acquire_stream(self, home_id: str) -> bool:
        if not self.can_open_stream(home_id):
            return False
        self.active_streams_by_home[home_id] = self.active_streams_by_home.get(home_id, 0) + 1
        return True

    def release_stream(self, home_id: str) -> None:
        current = self.active_streams_by_home.get(home_id, 0)
        if current > 1:
            self.active_streams_by_home[home_id] = current - 1
        else:
            self.active_streams_by_home.pop(home_id, None)


class RingPartnerClient:
    """Async Ring Partner API client (`https://api.amazonvision.com`, JSON:API, 100 req/s)."""

    BASE_URL = "https://api.amazonvision.com"
    RTSPS_BASE_URL = "rtsps://video.rtsp.amazonvision.com:322"

    def __init__(
        self,
        *,
        base_url: str = BASE_URL,
        rtsps_base_url: str = RTSPS_BASE_URL,
        rtsps_auth_strategy: RtspsAuthStrategy = RtspsAuthStrategy.BEARER_HEADER,
        budget: StreamBudgetManager | None = None,
        http_client: httpx.AsyncClient | None = None,
        max_retries: int = 3,
        base_backoff_sec: float = 1.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.rtsps_base_url = rtsps_base_url.rstrip("/")
        self.rtsps_auth_strategy = rtsps_auth_strategy
        self.budget = budget or StreamBudgetManager()
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(15.0))
        self._max_retries = max_retries
        self._base_backoff_sec = base_backoff_sec

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def build_rtsps_url(self, device_id: str, component_id: str | None = None) -> str:
        url = f"{self.rtsps_base_url}/v1/devices/{device_id}/stream"
        if component_id is not None:
            url = f"{url}?component_id={component_id}"
        return url

    def build_devices_url(self) -> str:
        return f"{self.base_url}/v1/devices?include=status,capabilities,location,configurations"

    def build_history_events_url(self, device_id: str) -> str:
        return f"{self.base_url}/v1/history/devices/{device_id}/events"

    def build_snapshot_url(self, device_id: str) -> str:
        return f"{self.base_url}/v1/devices/{device_id}/media/image/download"

    def build_clip_download_url(self, device_id: str) -> str:
        return f"{self.base_url}/v1/devices/{device_id}/media/video/download"

    def build_whep_session_url(self, device_id: str, component_id: str | None = None) -> str:
        url = f"{self.base_url}/v1/devices/{device_id}/media/streaming/whep/sessions"
        if component_id is not None:
            url = f"{url}?component_id={component_id}"
        return url

    async def _request_with_backoff(
        self,
        method: str,
        url: str,
        *,
        access_token: str | None = None,
        headers: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        content: bytes | str | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        req_headers = dict(headers or {})
        if access_token is not None:
            req_headers["Authorization"] = f"Bearer {access_token}"

        last_response: httpx.Response | None = None
        for attempt in range(self._max_retries + 1):
            resp = await self._client.request(
                method,
                url,
                headers=req_headers,
                json=json_body,
                data=data,
                content=content,
                params=params,
            )
            last_response = resp
            if resp.status_code == 401:
                raise RingUnauthorizedError(f"Ring API returned 401 for {method} {url}")

            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt >= self._max_retries:
                    return resp
                retry_after = resp.headers.get("Retry-After")
                if retry_after is not None and retry_after.isdigit():
                    delay = float(retry_after)
                else:
                    delay = self._base_backoff_sec * (2**attempt)
                logger.warning(
                    "ring_api_retry",
                    status_code=resp.status_code,
                    attempt=attempt + 1,
                    delay_sec=delay,
                    url=url,
                )
                await asyncio.sleep(delay)
                continue

            return resp

        assert last_response is not None
        return last_response

    async def exchange_authorization_code(
        self,
        *,
        auth_config: RingAuthConfig,
        code: str,
        code_verifier: str,
    ) -> OAuthTokenResponse:
        """Exchange PKCE S256 authorization code at https://oauth.ring.com/oauth/token."""
        resp = await self._request_with_backoff(
            "POST",
            auth_config.token_url,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": code_verifier,
                "client_id": auth_config.client_id,
                "client_secret": auth_config.client_secret,
                "redirect_uri": auth_config.redirect_uri,
            },
        )
        if resp.status_code >= 400:
            raise RingAuthError(f"Token exchange failed ({resp.status_code}): {resp.text[:300]}")
        payload = resp.json()
        return OAuthTokenResponse(
            access_token=str(payload["access_token"]),
            refresh_token=str(payload["refresh_token"]),
            expires_in=int(payload.get("expires_in", 14400)),
            token_type=str(payload.get("token_type", "Bearer")),
            scope=str(payload.get("scope", "")),
            ring_account_id=payload.get("ring_account_id")
            or payload.get("account_id")
            or payload.get("sub"),
        )

    async def refresh_access_token(
        self,
        *,
        auth_config: RingAuthConfig,
        refresh_token: str,
    ) -> OAuthTokenResponse:
        """Rotate OAuth refresh token; raises RingRefreshGrantRevokedError on `invalid_grant`."""
        resp = await self._request_with_backoff(
            "POST",
            auth_config.token_url,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": auth_config.client_id,
                "client_secret": auth_config.client_secret,
            },
        )
        if resp.status_code in (400, 401, 403):
            err_body = resp.text[:300]
            if "invalid_grant" in err_body.lower() or "revoked" in err_body.lower():
                raise RingRefreshGrantRevokedError(
                    f"Ring refresh token revoked/invalid_grant ({resp.status_code}): {err_body}"
                )
            raise RingAuthError(f"Token refresh failed ({resp.status_code}): {err_body}")
        if resp.status_code >= 500:
            raise RingAuthError(f"Transient Ring OAuth outage ({resp.status_code})")

        payload = resp.json()
        return OAuthTokenResponse(
            access_token=str(payload["access_token"]),
            refresh_token=str(payload["refresh_token"]),
            expires_in=int(payload.get("expires_in", 14400)),
            token_type=str(payload.get("token_type", "Bearer")),
            scope=str(payload.get("scope", "")),
            ring_account_id=payload.get("ring_account_id")
            or payload.get("account_id")
            or payload.get("sub"),
        )

    async def list_devices(self, access_token: str) -> list[DiscoveredCamera]:
        """Discover shared Ring cameras and surface power/plan/permission onboarding warnings."""
        resp = await self._request_with_backoff(
            "GET",
            self.build_devices_url(),
            access_token=access_token,
        )
        resp.raise_for_status()
        body = resp.json()
        raw_devices = body.get("data", []) if isinstance(body, dict) else []
        included_list = body.get("included", []) if isinstance(body, dict) else []
        included_by_key: dict[tuple[str, str], dict[str, Any]] = {
            (str(item.get("type", "")), str(item.get("id", ""))): item
            for item in included_list
            if isinstance(item, dict)
        }

        cameras: list[DiscoveredCamera] = []
        for item in raw_devices:
            if not isinstance(item, dict):
                continue
            dev_id = str(item.get("id", ""))
            attrs = item.get("attributes") or {}
            name = str(attrs.get("name") or attrs.get("description") or dev_id)

            # Inspect included status/configurations defensively (TODO(verify): exact JSON:API attr paths)
            status_attrs = _resolve_included_attrs(item, included_by_key, "status")
            config_attrs = _resolve_included_attrs(item, included_by_key, "configurations")
            cap_attrs = _resolve_included_attrs(item, included_by_key, "capabilities")

            raw_power = str(
                status_attrs.get("power_source")
                or config_attrs.get("power_source")
                or attrs.get("power_source")
                or "unknown"
            ).lower()
            if (
                "wire" in raw_power
                or "ac" in raw_power
                or "plug" in raw_power
                or "line" in raw_power
            ):
                power = PowerSource.WIRED
            elif "batt" in raw_power or "solar" in raw_power:
                power = PowerSource.BATTERY
            else:
                power = PowerSource.UNKNOWN

            online = str(
                status_attrs.get("online_status") or attrs.get("online_status") or "online"
            ).lower()
            has_plan = bool(status_attrs.get("has_active_plan", attrs.get("has_active_plan", True)))
            motion_enabled = bool(
                config_attrs.get(
                    "motion_detection_enabled", attrs.get("motion_events_enabled", True)
                )
            )
            recording_enabled = bool(
                config_attrs.get("recording_enabled", cap_attrs.get("recording_access", True))
            )
            components = [
                str(c) for c in (attrs.get("component_ids") or cap_attrs.get("component_ids") or [])
            ]

            warnings: list[str] = []
            if power == PowerSource.BATTERY:
                warnings.append(
                    "Battery-powered camera detected: WATCH micro-polling is throttled to protect "
                    "battery life; wired Indoor Cam is strongly recommended for fall monitoring."
                )
            if not has_plan:
                warnings.append(
                    "No active Ring base plan detected on this camera; live/recording access may fail."
                )
            if not motion_enabled:
                warnings.append(
                    "Motion detection appears disabled in the Ring app; fall triggers will not fire."
                )
            if not recording_enabled:
                warnings.append(
                    "Recording access appears disabled; pre-roll clip verification will be unavailable."
                )

            cameras.append(
                DiscoveredCamera(
                    device_id=dev_id,
                    name=name,
                    power_source=power,
                    online_status=online,
                    has_active_plan=has_plan,
                    motion_events_enabled=motion_enabled,
                    recording_access_enabled=recording_enabled,
                    component_ids=components,
                    onboarding_warnings=warnings,
                )
            )
        return cameras

    async def get_history_events(
        self,
        access_token: str,
        device_id: str,
        *,
        since_ms: int | None = None,
    ) -> list[RingHistoryEvent]:
        """Poll GET /v1/history/devices/{id}/events (fallback if staging suppresses webhooks)."""
        params: dict[str, Any] = {}
        if since_ms is not None:
            # TODO(verify): Confirm exact query parameter name (`since` / `start_time`) in Phase 1 probe.
            params["since_ms"] = since_ms
        resp = await self._request_with_backoff(
            "GET",
            self.build_history_events_url(device_id),
            access_token=access_token,
            params=params or None,
        )
        resp.raise_for_status()
        body = resp.json()
        raw_events = body.get("data", []) if isinstance(body, dict) else []
        events: list[RingHistoryEvent] = []
        for ev in raw_events:
            if not isinstance(ev, dict):
                continue
            attrs = ev.get("attributes") or {}
            ts_ms = int(attrs.get("timestamp") or ev.get("timestamp") or 0)
            if since_ms is not None and ts_ms <= since_ms:
                continue
            events.append(
                RingHistoryEvent(
                    event_id=str(ev.get("id") or f"{device_id}:{ts_ms}"),
                    device_id=device_id,
                    event_type=str(ev.get("type") or attrs.get("event_type") or "motion_detected"),
                    sub_type=str(attrs.get("sub_type") or "motion"),
                    timestamp_ms=ts_ms,
                    component_ids=[str(c) for c in (attrs.get("component_ids") or [])],
                )
            )
        events.sort(key=lambda e: e.timestamp_ms)
        return events

    async def download_snapshot(
        self,
        access_token: str,
        device_id: str,
        *,
        timestamp_ms: int,
        component_id: str | None = None,
    ) -> bytes | None:
        """POST /v1/devices/{id}/media/image/download; returns None cleanly on 404 (no recording)."""
        body: dict[str, Any] = {"type": "at_timestamp", "timestamp": timestamp_ms}
        if component_id is not None:
            # §3 multi-camera rule: send `components` array with exactly one entry on every download
            body["components"] = [component_id]

        resp = await self._request_with_backoff(
            "POST",
            self.build_snapshot_url(device_id),
            access_token=access_token,
            json_body=body,
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return bytes(resp.content)

    async def create_whep_session(
        self,
        access_token: str,
        device_id: str,
        *,
        offer_sdp: str,
        component_id: str | None = None,
    ) -> WhepSession:
        """Open a strictly video-only WebRTC/WHEP live session (ADR-003 fallback)."""
        assert_sdp_video_only(offer_sdp)
        resp = await self._request_with_backoff(
            "POST",
            self.build_whep_session_url(device_id, component_id=component_id),
            access_token=access_token,
            headers={"Content-Type": "application/sdp"},
            content=offer_sdp,
        )
        resp.raise_for_status()
        location = resp.headers.get("Location") or self.build_whep_session_url(
            device_id, component_id=component_id
        )
        if location.startswith("/"):
            location = f"{self.base_url}{location}"
        return WhepSession(
            session_url=location,
            answer_sdp=resp.text,
            device_id=device_id,
            component_id=component_id,
        )

    async def delete_whep_session(self, access_token: str, session_url: str) -> None:
        """Close an open WHEP session via HTTP DELETE."""
        resp = await self._request_with_backoff(
            "DELETE",
            session_url,
            access_token=access_token,
        )
        if resp.status_code not in (200, 202, 204, 404):
            resp.raise_for_status()

    async def download_clip(
        self,
        access_token: str,
        device_id: str,
        start_ms: int,
        end_ms: int,
        component_id: str | None = None,
    ) -> bytes:
        # TODO(verify): Confirm exact JSON:API request body fields for POST /v1/devices/{id}/media/video/download
        # via Ring MCP / official Python recording sample before enabling pre-roll clip fetches.
        payload: dict[str, Any] = {
            "start_timestamp": start_ms,
            "end_timestamp": end_ms,
        }
        if component_id is not None:
            payload["components"] = [component_id]
        resp = await self._request_with_backoff(
            "POST",
            self.build_clip_download_url(device_id),
            access_token=access_token,
            json_body=payload,
        )
        resp.raise_for_status()
        return bytes(resp.content)


def _resolve_included_attrs(
    device_item: dict[str, Any],
    included_by_key: dict[tuple[str, str], dict[str, Any]],
    rel_name: str,
) -> dict[str, Any]:
    rels = device_item.get("relationships") or {}
    rel_obj = rels.get(rel_name) or {}
    rel_data = rel_obj.get("data")
    if isinstance(rel_data, dict):
        inc = included_by_key.get((str(rel_data.get("type", "")), str(rel_data.get("id", ""))))
        if inc and isinstance(inc.get("attributes"), dict):
            return dict(inc["attributes"])
    return {}
