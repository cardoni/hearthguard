"""Tests for Ring HTTP 416 MEDIA_NOT_FOUND handling, event multi-snapshot sampling, and token redaction."""

from __future__ import annotations

import base64
import json

import cv2
import httpx
import numpy as np
import pytest
from sqlalchemy import select

from hearthguard_core.clock import SimulatedClock
from hearthguard_core.crypto import TokenCipher, generate_encryption_key_b64
from hearthguard_core.db.models import (
    AnalyzedMediaChunkRow,
    CameraRow,
    HomeRow,
    RingAccountRow,
)
from hearthguard_core.db.queue import DurableJobQueue
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import PowerSource
from hearthguard_ring_client.auth import RingAuthConfig
from hearthguard_ring_client.ring_partner import (
    RingPartnerClient,
    redact_access_token_in_text,
)
from hearthguard_ring_client.transports import (
    PowerAwareSnapshotProvider,
    fetch_event_snapshot_sequence,
    sample_event_snapshot_timestamps,
)
from hearthguard_vision.runtime import MultiHomeVisionRuntime, NoOpDetectorPoseEngine


def _make_jpeg(shade: int) -> bytes:
    img = np.full((120, 160, 3), shade, dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def test_redact_access_token_in_text_scrubs_jwt_query_params() -> None:
    raw = (
        "[Errno 5] Input/output error: "
        "'rtsps://video.rtsp.amazonvision.com:322/v1/devices/dev1/stream"
        "?access_token=eyJhbGciOiJSUzI1NiJ9.secret.sig&foo=bar'"
    )
    scrubbed = redact_access_token_in_text(raw)
    assert "eyJhbGciOiJSUzI1NiJ9" not in scrubbed
    assert "secret.sig" not in scrubbed
    assert "access_token=[REDACTED]&foo=bar" in scrubbed


def test_sample_event_snapshot_timestamps_spaces_within_window() -> None:
    ts = sample_event_snapshot_timestamps(1_000_000, 1_012_000, max_samples=4)
    assert len(ts) == 4
    assert ts == sorted(ts)
    assert ts[0] > 1_000_000
    assert ts[-1] < 1_012_000


@pytest.mark.asyncio
async def test_download_snapshot_416_falls_back_to_history_snapshot() -> None:
    """HTTP 416 MEDIA_NOT_FOUND at `now_ms` must return None so history_snapshot fallback runs."""
    now_ms = 1_764_500_100_000
    hist_start_ms = now_ms - 45_000
    hist_end_ms = now_ms - 33_000
    snap_jpeg = _make_jpeg(110)
    requested_ts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/devices/cam_416/media/image/download":
            body = json.loads(request.content.decode("utf-8"))
            ts = int(body["timestamp"])
            requested_ts.append(ts)
            if ts >= now_ms - 5_000:
                return httpx.Response(
                    416,
                    json={
                        "errors": [
                            {
                                "status": "416",
                                "code": "MEDIA_NOT_FOUND",
                                "detail": "No media found in time range",
                            }
                        ]
                    },
                )
            return httpx.Response(200, content=snap_jpeg, headers={"Content-Type": "image/jpeg"})
        if request.url.path == "/v1/history/devices/cam_416/events":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "ev_hist_416",
                            "type": "motion",
                            "attributes": {
                                "sub_type": "human",
                                "start": hist_start_ms,
                                "end": hist_end_ms,
                            },
                        }
                    ]
                },
            )
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    ring_client = RingPartnerClient(http_client=http)
    provider = PowerAwareSnapshotProvider(ring_client=ring_client)

    res = await provider.fetch_watch_snapshot(
        access_token="tok_123",
        device_id="cam_416",
        home_id="h1",
        power_source=PowerSource.WIRED,
        timestamp_ms=now_ms,
    )
    assert res.frame is not None
    assert res.source_kind == "history_snapshot"
    assert res.is_fresh is True
    assert len(requested_ts) == 2
    assert requested_ts[0] == now_ms
    assert hist_start_ms <= requested_ts[1] <= hist_end_ms

    await http.aclose()


@pytest.mark.asyncio
async def test_fetch_event_snapshot_sequence_deduplicates_and_skips_416() -> None:
    start_ms = 1_764_500_000_000
    end_ms = start_ms + 12_000
    jpegs = [_make_jpeg(60), _make_jpeg(60), _make_jpeg(120), _make_jpeg(180)]
    call_idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_idx
        if request.url.path == "/v1/devices/cam_seq/media/image/download":
            idx = call_idx
            call_idx += 1
            if idx == 2:
                return httpx.Response(416, json={"errors": [{"status": "416"}]})
            return httpx.Response(200, content=jpegs[idx], headers={"Content-Type": "image/jpeg"})
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    ring_client = RingPartnerClient(http_client=http)
    frames, egress_mb = await fetch_event_snapshot_sequence(
        ring_client=ring_client,
        access_token="tok_seq",
        device_id="cam_seq",
        home_id="h1",
        start_ms=start_ms,
        end_ms=end_ms,
        max_samples=4,
    )
    # idx 0 (shade 60), idx 1 (dup shade 60 -> skipped), idx 2 (416 -> skipped), idx 3 (shade 180)
    assert len(frames) == 2
    assert all(f.metadata.has_audio is False for f in frames)
    assert frames[0].metadata.timestamp_ms < frames[1].metadata.timestamp_ms
    assert egress_mb > 0.0

    await http.aclose()


@pytest.mark.asyncio
async def test_runtime_ring_clip_403_uses_event_snapshots_without_416_error() -> None:
    clock = SimulatedClock(start_ms=1_764_500_100_000)
    ev_start = clock.now_ms() - 25_000
    ev_end = clock.now_ms() - 13_000
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    cipher = TokenCipher({"k1": base64.b64decode(generate_encryption_key_b64())}, primary_kid="k1")

    snaps = [_make_jpeg(50), _make_jpeg(100), _make_jpeg(150), _make_jpeg(200)]
    snap_idx = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal snap_idx
        if request.url.path == "/v1/devices/cam_ev/media/video/download":
            return httpx.Response(403, json={"errors": [{"status": "403"}]})
        if request.url.path == "/v1/devices/cam_ev/media/image/download":
            payload = snaps[snap_idx % len(snaps)]
            snap_idx += 1
            return httpx.Response(200, content=payload, headers={"Content-Type": "image/jpeg"})
        return httpx.Response(404)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    ring_client = RingPartnerClient(http_client=http)

    async with db.session() as session, session.begin():
        session.add(
            HomeRow(
                home_id="home_ev",
                org_id="family_default",
                display_name="Event Home",
                created_at_ms=clock.now_ms(),
                updated_at_ms=clock.now_ms(),
            )
        )
        await session.flush()
        session.add(
            RingAccountRow(
                ring_account_id="acct_ev",
                home_id="home_ev",
                org_id="family_default",
                auth_status="ACTIVE",
                access_token_enc=cipher.encrypt("tok_ev", aad="acct_ev").ciphertext_b64,
                refresh_token_enc=cipher.encrypt("ref_ev", aad="acct_ev").ciphertext_b64,
                token_kid="k1",
                token_version=1,
                expires_at_ms=clock.now_ms() + 3_600_000,
                last_refresh_at_ms=clock.now_ms(),
                created_at_ms=clock.now_ms(),
                updated_at_ms=clock.now_ms(),
            )
        )
        await session.flush()
        session.add(
            CameraRow(
                camera_id="cam_ev",
                home_id="home_ev",
                ring_account_id="acct_ev",
                org_id="family_default",
                room_name="Living Room",
                online_status="online",
                recording_access_enabled=True,
                created_at_ms=clock.now_ms(),
                updated_at_ms=clock.now_ms(),
            )
        )
        await session.flush()
        queue = DurableJobQueue(is_postgres=False)
        await queue.enqueue_job(
            session,
            home_id="home_ev",
            camera_id="cam_ev",
            job_type="ring_clip",
            payload={
                "event_id": "ev_001",
                "start_timestamp_ms": ev_start,
                "end_timestamp_ms": ev_end,
            },
            now_ms=clock.now_ms(),
        )

    runtime = MultiHomeVisionRuntime(
        db=db,
        engine=NoOpDetectorPoseEngine(),
        ring_client=ring_client,
        cipher=cipher,
        auth_config=RingAuthConfig(
            client_id="c",
            client_secret="s",
            redirect_uri="http://localhost:8080/auth/ring/callback",
        ),
        clock=clock,
        worker_id="vision-test-ev-snaps",
    )
    summary = await runtime.process_one_job()
    assert summary is not None
    assert summary.frames_processed == 4

    async with db.session() as session:
        chunk = (
            await session.execute(
                select(AnalyzedMediaChunkRow).where(
                    AnalyzedMediaChunkRow.external_chunk_key == "ring_clip:cam_ev:ev_001"
                )
            )
        ).scalar_one()
        assert chunk.status == "ANALYZED"
        assert chunk.source_kind == "event_snapshots"
        assert chunk.frames_analyzed == 4
        assert chunk.error_message is None

    await runtime.aclose()
    await http.aclose()
    await db.dispose()
