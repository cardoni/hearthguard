"""In-memory live debug pose-overlay frame hub & WCAG-friendly HTML inspector (Phase 1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class DebugCameraFrame:
    camera_id: str
    jpeg_bytes: bytes
    timestamp_ms: int
    camera_state: str
    person_count: int
    inference_ms: float
    meta: dict[str, Any] = field(default_factory=dict)


class DebugFrameHub:
    """Stores the latest face-blurred pose-overlay frame per camera for live staging verification."""

    def __init__(self) -> None:
        self._frames: dict[str, DebugCameraFrame] = {}

    def publish(self, frame: DebugCameraFrame) -> None:
        self._frames[frame.camera_id] = frame

    def get(self, camera_id: str) -> DebugCameraFrame | None:
        return self._frames.get(camera_id)

    def list_cameras(self) -> list[dict[str, Any]]:
        return [
            {
                "camera_id": f.camera_id,
                "timestamp_ms": f.timestamp_ms,
                "camera_state": f.camera_state,
                "person_count": f.person_count,
                "inference_ms": round(f.inference_ms, 2),
                "meta": f.meta,
            }
            for f in self._frames.values()
        ]


DEBUG_LIVE_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>HearthGuard Staging — Live Pose Overlay Debug</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, sans-serif; background: #0f1115; color: #f1f5f9; margin: 0; padding: 1.5rem; }
    h1 { font-size: 1.4rem; margin: 0 0 0.5rem 0; }
    p.sub { color: #cbd5e1; margin-top: 0; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 1rem; margin-top: 1rem; }
    .card { background: #1a1f29; border: 1px solid #334155; border-radius: 10px; padding: 1rem; }
    .card img { width: 100%; border-radius: 6px; background: #020617; min-height: 220px; object-fit: contain; }
    .meta { display: flex; justify-content: space-between; font-size: 0.9rem; margin-top: 0.5rem; color: #e2e8f0; }
    .badge { padding: 2px 8px; border-radius: 999px; font-weight: 600; background: #1e293b; border: 1px solid #475569; }
    .badge.ACTIVE { background: #14532d; border-color: #22c55e; }
    .badge.INCIDENT, .badge.DOWN_SUSPECTED { background: #7f1d1d; border-color: #ef4444; }
  </style>
</head>
<body>
  <main>
    <h1>HearthGuard — Live Pose Overlay Debug</h1>
    <p class="sub">Video-only staging view (faces blurred in memory; auto-refreshes every 500ms).</p>
    <div id="grid" class="grid" aria-live="polite">Loading cameras...</div>
  </main>
  <script>
    async function refresh() {
      const res = await fetch('/debug/cameras');
      const data = await res.json();
      const grid = document.getElementById('grid');
      if (!data.cameras.length) {
        grid.innerHTML = '<div class="card">No active pose overlay frames received yet. Trigger motion or run replay worker.</div>';
        return;
      }
      grid.innerHTML = data.cameras.map(c => `
        <article class="card">
          <img alt="Live pose overlay for ${c.camera_id}" src="/debug/snapshot/${encodeURIComponent(c.camera_id)}?t=${Date.now()}" />
          <div class="meta">
            <strong>${c.camera_id}</strong>
            <span class="badge ${c.camera_state}">${c.camera_state}</span>
            <span>Persons: ${c.person_count} | ${c.inference_ms} ms</span>
          </div>
        </article>
      `).join('');
    }
    refresh();
    setInterval(refresh, 500);
  </script>
</body>
</html>
"""
