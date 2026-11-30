"""Universal vendor-agnostic FrameSource and CameraSource interfaces (ADR-003 & ADR-005)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import numpy as np
from numpy.typing import NDArray

from hearthguard_core.schemas import FrameMetadata


class VideoOnlyViolationError(RuntimeError):
    """Raised if any transport attempts to open, decode, or persist audio (CA Penal Code §632)."""


@dataclass(frozen=True)
class VideoFrame:
    """In-memory video-only BGR frame paired with immutable metadata."""

    image_bgr: NDArray[np.uint8]
    metadata: FrameMetadata


@dataclass(frozen=True)
class SnapshotResult:
    """Result returned by SnapshotProvider during WATCH mode."""

    frame: VideoFrame | None
    is_fresh: bool
    source_kind: str  # "image_download" | "rtsps_micro_probe" | "replay"


@runtime_checkable
class FrameSource(Protocol):
    """Universal frame stream abstraction shared by Ring, LAN RTSP, Edge, and MP4 Replay."""

    def iter_frames(
        self,
        *,
        target_fps: float = 5.0,
        start_timestamp_ms: int = 0,
    ) -> Iterator[VideoFrame]:
        """Yield decoded BGR frames strictly without audio."""
        ...

    def fetch_snapshot(self, timestamp_ms: int) -> SnapshotResult:
        """Fetch a single video-only frame for WATCH polling."""
        ...

    def close(self) -> None:
        """Release any open transport handles."""
        ...


@runtime_checkable
class CameraSource(FrameSource, Protocol):
    """Extended interface for cloud/LAN camera adapters supporting clip download."""

    def download_clip(
        self,
        device_id: str,
        start_ms: int,
        end_ms: int,
        component_id: str | None = None,
    ) -> bytes:
        """Download a short MP4 pre-roll clip (video-only decode downstream)."""
        ...
