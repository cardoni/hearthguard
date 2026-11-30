"""HearthGuard Ring Partner API client, dual-mode OAuth, and universal FrameSource contracts."""

from hearthguard_ring_client.auth import (
    AuthLinkingStrategy,
    PartnerInitiatedPkceStrategy,
    PkcePair,
    RingAuthConfig,
    RingInitiatedLinkingStrategy,
    generate_pkce_pair,
    verify_ring_webhook_signature,
)
from hearthguard_ring_client.replay_source import ReplayFileFrameSource, detect_ir_night_mode
from hearthguard_ring_client.ring_partner import (
    DiscoveredCamera,
    RingPartnerClient,
    RtspsAuthStrategy,
    StreamBudgetManager,
)
from hearthguard_ring_client.source import (
    CameraSource,
    FrameSource,
    SnapshotResult,
    VideoFrame,
    VideoOnlyViolationError,
)

__all__ = [
    "AuthLinkingStrategy",
    "CameraSource",
    "DiscoveredCamera",
    "FrameSource",
    "PartnerInitiatedPkceStrategy",
    "PkcePair",
    "ReplayFileFrameSource",
    "RingAuthConfig",
    "RingInitiatedLinkingStrategy",
    "RingPartnerClient",
    "RtspsAuthStrategy",
    "SnapshotResult",
    "StreamBudgetManager",
    "VideoFrame",
    "VideoOnlyViolationError",
    "detect_ir_night_mode",
    "generate_pkce_pair",
    "verify_ring_webhook_signature",
]
