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
    const ALLOWED_STATES = new Set(['IDLE', 'ACTIVE', 'WATCH', 'DOWN_SUSPECTED', 'INCIDENT', 'COOLDOWN']);

    function renderEmpty(grid, message) {
      const card = document.createElement('div');
      card.className = 'card';
      card.textContent = message;
      grid.replaceChildren(card);
    }

    function buildCameraCard(c) {
      const cameraId = String(c.camera_id ?? '');
      const cameraState = String(c.camera_state ?? 'UNKNOWN');
      const personCount = Number(c.person_count ?? 0);
      const inferenceMs = Number(c.inference_ms ?? 0);

      const article = document.createElement('article');
      article.className = 'card';

      const img = document.createElement('img');
      img.alt = 'Live pose overlay for ' + cameraId;
      img.src = '/debug/snapshot/' + encodeURIComponent(cameraId) + '?t=' + Date.now();
      article.appendChild(img);

      const meta = document.createElement('div');
      meta.className = 'meta';

      const title = document.createElement('strong');
      title.textContent = cameraId;
      meta.appendChild(title);

      const badge = document.createElement('span');
      badge.className = 'badge';
      if (ALLOWED_STATES.has(cameraState)) {
        badge.classList.add(cameraState);
      }
      badge.textContent = cameraState;
      meta.appendChild(badge);

      const stats = document.createElement('span');
      stats.textContent = 'Persons: ' + personCount + ' | ' + inferenceMs + ' ms';
      meta.appendChild(stats);

      article.appendChild(meta);
      return article;
    }

    async function refresh() {
      const grid = document.getElementById('grid');
      const res = await fetch('/debug/cameras', { credentials: 'same-origin' });
      if (!res.ok) {
        renderEmpty(grid, 'Failed to load debug cameras (HTTP ' + res.status + ').');
        return;
      }
      const data = await res.json();
      if (!Array.isArray(data.cameras) || !data.cameras.length) {
        renderEmpty(grid, 'No active pose overlay frames received yet. Trigger motion or run replay worker.');
        return;
      }
      grid.replaceChildren(...data.cameras.map(buildCameraCard));
    }
    refresh();
    setInterval(refresh, 500);
  </script>
</body>
</html>
"""
