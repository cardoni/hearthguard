"""Clock abstractions enabling deterministic replay and simulated-time tests."""

from __future__ import annotations

import time
from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    """Monotonic/wall-clock interface injected across vision, replay, and rules."""

    def now_ms(self) -> int:
        """Current timestamp in milliseconds since epoch."""
        ...

    def now_sec(self) -> float:
        """Current timestamp in seconds since epoch."""
        ...


class SystemClock:
    """Production wall-clock implementation."""

    def now_ms(self) -> int:
        return int(time.time() * 1000)

    def now_sec(self) -> float:
        return time.time()


class SimulatedClock:
    """Deterministic clock for offline MP4 replay and unit/integration tests."""

    def __init__(self, start_ms: int = 1_764_460_800_000) -> None:
        self._now_ms = start_ms

    def now_ms(self) -> int:
        return self._now_ms

    def now_sec(self) -> float:
        return self._now_ms / 1000.0

    def set_ms(self, timestamp_ms: int) -> None:
        if timestamp_ms < self._now_ms:
            raise ValueError(
                f"SimulatedClock cannot move backwards: {timestamp_ms} < {self._now_ms}"
            )
        self._now_ms = timestamp_ms

    def advance(self, seconds: float) -> int:
        if seconds < 0:
            raise ValueError(f"Cannot advance clock by negative duration: {seconds}")
        self._now_ms += round(seconds * 1000)
        return self._now_ms
