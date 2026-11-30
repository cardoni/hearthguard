"""Typed Ring Partner API client skeleton with explicit TODO(verify) fences (Phase 1 target).

Every unverified §3 Ring Partner API detail (RTSPS auth header vs query param, video/download
body schema, session caps, image/download idle freshness, staging webhook behavior) is fenced
strictly inside this module so zero guesses leak into business logic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from pydantic import BaseModel, Field

from hearthguard_core.schemas import PowerSource


class RtspsAuthStrategy(StrEnum):
    """Pluggable RTSPS auth mode pending Phase 1 doc/staging verification."""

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
    has_active_plan: bool = False
    motion_events_enabled: bool = True
    recording_access_enabled: bool = True
    component_ids: list[str] = Field(default_factory=list)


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
    """Official Ring Partner API client (`https://api.amazonvision.com`, JSON:API).

    Phase 0 provides the typed boundary and URL builders; live HTTP/RTSPS transport
    probe and implementation land in Phase 1 after verifying §3 unknowns.
    """

    BASE_URL = "https://api.amazonvision.com"
    RTSPS_BASE_URL = "rtsps://video.rtsp.amazonvision.com:322"

    def __init__(
        self,
        *,
        rtsps_auth_strategy: RtspsAuthStrategy = RtspsAuthStrategy.BEARER_HEADER,
        budget: StreamBudgetManager | None = None,
    ) -> None:
        self.rtsps_auth_strategy = rtsps_auth_strategy
        self.budget = budget or StreamBudgetManager()

    def build_rtsps_url(self, device_id: str, component_id: str | None = None) -> str:
        """Build verified Ring RTSPS stream URL (auth fenced behind RtspsAuthStrategy)."""
        url = f"{self.RTSPS_BASE_URL}/v1/devices/{device_id}/stream"
        if component_id is not None:
            url = f"{url}?component_id={component_id}"
        return url

    def build_devices_url(self) -> str:
        return f"{self.BASE_URL}/v1/devices?include=status,capabilities,location,configurations"

    def build_history_events_url(self, device_id: str) -> str:
        """Fallback polling endpoint if Ring staging suppresses motion webhooks."""
        return f"{self.BASE_URL}/v1/history/devices/{device_id}/events"

    def build_snapshot_url(self, device_id: str) -> str:
        return f"{self.BASE_URL}/v1/devices/{device_id}/media/image/download"

    def build_clip_download_url(self, device_id: str) -> str:
        return f"{self.BASE_URL}/v1/devices/{device_id}/media/video/download"

    def build_whep_session_url(self, device_id: str, component_id: str | None = None) -> str:
        url = f"{self.BASE_URL}/v1/devices/{device_id}/media/streaming/whep/sessions"
        if component_id is not None:
            url = f"{url}?component_id={component_id}"
        return url

    def download_clip(
        self,
        device_id: str,
        start_ms: int,
        end_ms: int,
        component_id: str | None = None,
    ) -> bytes:
        # TODO(verify): Confirm JSON:API request body fields for POST /v1/devices/{id}/media/video/download
        # and multi-camera `components: [component_id]` schema in Phase 1.
        raise NotImplementedError(
            f"RingPartnerClient.download_clip({device_id}, {start_ms}..{end_ms}, "
            f"component={component_id}) pending Phase 1 Ring API schema verification."
        )
