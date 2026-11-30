"""Optional face-blurred VLM second-opinion verifier with strict cost caps & kill-switch.

Default configuration sets `vlm_enabled=False` until Ring Partner Agreement rules on
sending blurred crops to external VLM APIs are confirmed (docs/RING_UNKNOWNS.md #9).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, Field


class VlmVerdict(BaseModel):
    """Strict JSON schema returned by a VLM second-opinion check."""

    is_person_on_floor_not_furniture: bool
    posture: Literal[
        "lying_floor", "collapsed_floor", "seated_floor", "furniture", "standing", "unclear"
    ]
    appears_recovering: bool = False
    confidence: float = Field(ge=0.0, le=1.0)
    skipped_reason: str | None = None


class SecondOpinionVerifier(Protocol):
    """Protocol for an optional 3-frame temporal filmstrip VLM verifier."""

    def verify(
        self,
        *,
        home_id: str,
        blurred_jpeg_b64_frames: Sequence[str],
        room_name: str,
        down_tier: str,
    ) -> VlmVerdict | None: ...


class NoOpVlmVerifier:
    """Safe offline / disabled default verifier."""

    def verify(
        self,
        *,
        home_id: str,
        blurred_jpeg_b64_frames: Sequence[str],
        room_name: str,
        down_tier: str,
    ) -> VlmVerdict | None:
        del home_id, blurred_jpeg_b64_frames, room_name, down_tier
        return None


@dataclass
class BudgetedVlmVerifier:
    """Enforces `vlm_enabled` kill-switch and per-home monthly call cap to protect <$3/home/mo."""

    delegate: SecondOpinionVerifier
    vlm_enabled: bool = False
    monthly_cap_per_home: int = 30
    calls_by_home: dict[str, int] | None = None

    def __post_init__(self) -> None:
        if self.calls_by_home is None:
            self.calls_by_home = {}

    def verify(
        self,
        *,
        home_id: str,
        blurred_jpeg_b64_frames: Sequence[str],
        room_name: str,
        down_tier: str,
    ) -> VlmVerdict | None:
        if not self.vlm_enabled or not blurred_jpeg_b64_frames:
            return None
        assert self.calls_by_home is not None
        used = self.calls_by_home.get(home_id, 0)
        if used >= self.monthly_cap_per_home:
            return None
        self.calls_by_home[home_id] = used + 1
        return self.delegate.verify(
            home_id=home_id,
            blurred_jpeg_b64_frames=blurred_jpeg_b64_frames[:5],
            room_name=room_name,
            down_tier=down_tier,
        )
