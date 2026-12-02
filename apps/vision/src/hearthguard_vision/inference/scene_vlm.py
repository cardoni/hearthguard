"""Opt-in face-blurred Scene Hazard & Visual Q&A analyzer (Phase 2).

Hard Privacy & Partner Agreement Guardrails:
- Disabled by default (`vlm_enabled=False`, `scene_hazards_enabled=False`) until Ring Partner
  Agreement rules on sending face-blurred frames to external VLMs are confirmed
  (`docs/RING_UNKNOWNS.md` #9).
- Accepts ONLY face-blurred JPEG payloads (raw unblurred frames are never passed).
- Enforces strict per-home monthly call budgets to protect HearthGuard's <$3/home/mo COGS target.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, Field

HazardKind = Literal["trip_hazard", "kitchen_stove", "none"]


class HazardVerdict(BaseModel):
    """Structured verdict for an opt-in face-blurred scene safety check."""

    hazard_type: HazardKind = "none"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    location_hint: str = ""
    summary: str = ""


class SceneHazardAnalyzer(Protocol):
    """Protocol for an optional face-blurred scene safety analyzer."""

    def inspect_blurred_frame(
        self,
        *,
        home_id: str,
        room_name: str,
        blurred_jpeg_b64: str,
        check_kitchen_stove: bool = False,
    ) -> HazardVerdict | None: ...


class NoOpSceneHazardAnalyzer:
    """Safe offline / zero-egress default analyzer."""

    def inspect_blurred_frame(
        self,
        *,
        home_id: str,
        room_name: str,
        blurred_jpeg_b64: str,
        check_kitchen_stove: bool = False,
    ) -> HazardVerdict | None:
        del home_id, room_name, blurred_jpeg_b64, check_kitchen_stove
        return None


@dataclass
class BudgetedSceneHazardAnalyzer:
    """Wraps a SceneHazardAnalyzer with explicit opt-in kill-switches and monthly home cap."""

    delegate: SceneHazardAnalyzer
    vlm_enabled: bool = False
    scene_hazards_enabled: bool = False
    monthly_cap_per_home: int = 30
    calls_by_home: dict[str, int] | None = None

    def __post_init__(self) -> None:
        if self.calls_by_home is None:
            self.calls_by_home = {}

    def inspect_blurred_frame(
        self,
        *,
        home_id: str,
        room_name: str,
        blurred_jpeg_b64: str,
        check_kitchen_stove: bool = False,
    ) -> HazardVerdict | None:
        if not (self.vlm_enabled and self.scene_hazards_enabled and blurred_jpeg_b64):
            return None
        assert self.calls_by_home is not None
        used = self.calls_by_home.get(home_id, 0)
        if used >= self.monthly_cap_per_home:
            return None
        self.calls_by_home[home_id] = used + 1
        return self.delegate.inspect_blurred_frame(
            home_id=home_id,
            room_name=room_name,
            blurred_jpeg_b64=blurred_jpeg_b64,
            check_kitchen_stove=check_kitchen_stove,
        )
