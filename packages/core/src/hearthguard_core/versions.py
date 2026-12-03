"""Algorithm and pipeline version identifiers stamped on analyzed media, telemetry, and digests."""

from __future__ import annotations

import os

VISION_PIPELINE_VERSION = "vision-0.5.0"
SUMMARY_PIPELINE_VERSION = "summary-0.5.0"


def _git_sha_suffix() -> str:
    raw = os.environ.get("HEARTHGUARD_GIT_SHA", "").strip()
    if not raw:
        return ""
    cleaned = "".join(ch for ch in raw if ch.isalnum())[:8]
    return f"+{cleaned}" if cleaned else ""


def get_vision_pipeline_version() -> str:
    """Return the active vision algorithm version string (capped to 64 chars)."""
    override = os.environ.get("HEARTHGUARD_VISION_PIPELINE_VERSION", "").strip()
    base = override or VISION_PIPELINE_VERSION
    return f"{base}{_git_sha_suffix()}"[:64]


def get_summary_pipeline_version() -> str:
    """Return the active backend summarization/rules version string (capped to 64 chars)."""
    override = os.environ.get("HEARTHGUARD_SUMMARY_PIPELINE_VERSION", "").strip()
    base = override or SUMMARY_PIPELINE_VERSION
    return f"{base}{_git_sha_suffix()}"[:64]
