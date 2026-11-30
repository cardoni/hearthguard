"""Dataset and scenario manifest schemas with license-compliance tracking (§8)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ScenarioCategory = Literal[
    "fall_in_view",
    "long_lie_60s",
    "watch_long_lie",
    "negative_furniture",
    "negative_adl",
    "negative_pet",
    "negative_caregiver",
    "negative_tv",
    "negative_lens_distortion",
]


class ScenarioSpec(BaseModel):
    """Ground-truth specification for one offline evaluation scenario."""

    scenario_id: str
    description: str
    category: ScenarioCategory
    dataset_source: str = "hearthguard_synthetic_v1"
    license: str = "Apache-2.0 (in-repo generated)"
    commercial_safe: bool = True
    expected_incident: bool
    is_in_view_fall: bool = False
    is_long_lie_60s: bool = False
    fall_onset_sec: float | None = None
    simulated_preroll_lag_sec: float = 0.0
    duration_sec: float = Field(gt=0.0)
    fps: float = Field(default=5.0, gt=0.0)
    is_ir_night: bool = False
    use_watch_polling: bool = False
    inject_track_id_flicker: bool = False
