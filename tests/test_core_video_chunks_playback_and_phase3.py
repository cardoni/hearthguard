"""End-to-end tests for Ring video clip analysis, durable analyzed-chunk ledger, multi-frame alert playback & Phase 3 camera registration."""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
from typing import Any

import av
import httpx
import numpy as np
import pytest
from numpy.typing import NDArray
from sqlalchemy import select

from hearthguard_backend.app import create_app
from hearthguard_core.clock import SimulatedClock
from hearthguard_core.crypto import TokenCipher, generate_encryption_key_b64
from hearthguard_core.db.models import (
    AnalyzedMediaChunkRow,
    CameraRow,
    HomeRow,
    RingAccountRow,
)
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.schemas import BoundingBox, Keypoint, ObjectDetection, Pose17
from hearthguard_ring_client.auth import RingAuthConfig
from hearthguard_ring_client.ring_partner import RingPartnerClient
from hearthguard_ring_client.transports import decode_clip_bytes_video_only
from hearthguard_vision.inference.base import COCO_PERSON_ID, FrameInferenceResult
from hearthguard_vision.runtime import MultiHomeVisionRuntime


def _encode_synthetic_mp4_bytes(num_frames: int = 12, fps: int = 4) -> bytes:
    """Create a real in-memory MP4 video clip via PyAV for video-only decode verification."""
    buf = io.BytesIO()
    with av.open(buf, mode="w", format="mp4") as container:
        stream = container.add_stream("mpeg4", rate=fps)
        stream.width = 160
        stream.height = 120
        stream.pix_fmt = "yuv420p"
        for idx in range(num_frames):
            img = np.full((120, 160, 3), 40 + idx * 8, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(img, format="bgr24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return buf.getvalue()


class _PersonAlwaysEngine:
    """Deterministic detector that returns a standing person on every decoded clip frame."""

    model_name: str = "test-person-clip-engine"

    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        del frame_bgr, timestamp_ms
        kps = tuple(Keypoint(x=0.5, y=0.25 + (i % 5) * 0.12, confidence=0.9) for i in range(17))
        det = ObjectDetection(
            class_id=COCO_PERSON_ID,
            class_name="person",
            confidence=0.92,
            bbox=BoundingBox(x1=0.40, y1=0.20, x2=0.60, y2=0.82),
            pose=Pose17(keypoints=kps),
        )
        return FrameInferenceResult(persons=[det], inference_ms=5.2, model_name=self.model_name)


def test_decode_clip_bytes_video_only_decodes_mp4_strictly_without_audio() -> None:
    clip_bytes = _encode_synthetic_mp4_bytes(num_frames=12, fps=4)
    assert len(clip_bytes) > 500
    frames = decode_clip_bytes_video_only(
        clip_bytes,
        camera_id="cam_ring_01",
        home_id="home_clip",
        base_timestamp_ms=1_764_500_000_000,
        target_fps=4.0,
        max_frames=16,
    )
    assert len(frames) >= 4
    assert all(f.metadata.has_audio is False for f in frames)
    assert all(f.metadata.width == 160 and f.metadata.height == 120 for f in frames)
    # Timestamps are monotonically non-decreasing
    ts = [f.metadata.timestamp_ms for f in frames]
    assert ts == sorted(ts)


@pytest.mark.asyncio
async def test_ring_clip_webhook_and_history_scan_mark_chunks_analyzed_once() -> None:
    clock = SimulatedClock(start_ms=1_764_500_000_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    cipher = TokenCipher({"k1": base64.b64decode(generate_encryption_key_b64())}, primary_kid="k1")
    clip_bytes = _encode_synthetic_mp4_bytes(num_frames=10, fps=4)
    clip_download_calls: list[dict[str, Any]] = []

    def _mock_ring_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/devices/cam_ring_clip/media/video/download":
            clip_download_calls.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, content=clip_bytes, headers={"Content-Type": "video/mp4"})
        if path == "/v1/history/devices/cam_ring_clip/events":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "ring_ev_clip_001",
                            "type": "recording_available",
                            "attributes": {
                                "sub_type": "human",
                                "start": clock.now_ms() - 15_000,
                                "end": clock.now_ms() - 5_000,
                            },
                        },
                        {
                            "id": "ring_ev_clip_002",
                            "type": "motion_detected",
                            "attributes": {
                                "sub_type": "human",
                                "start": clock.now_ms() - 4_000,
                                "end": clock.now_ms() - 1_000,
                            },
                        },
                    ]
                },
            )
        return httpx.Response(404)

    ring_http = httpx.AsyncClient(transport=httpx.MockTransport(_mock_ring_handler))
    ring_client = RingPartnerClient(http_client=ring_http)
    auth_cfg = RingAuthConfig(
        client_id="unconfigured_client_id",
        client_secret="unconfigured_client_secret",
        redirect_uri="http://localhost:8080/auth/ring/callback",
    )

    hmac_secret = "ring-clip-webhook-secret"
    admin_key = "admin-secret-key"
    internal_key = "internal-secret-key"

    app = create_app(
        db=db,
        ring_client=ring_client,
        cipher=cipher,
        auth_config=auth_cfg,
        webhook_hmac_secret=hmac_secret,
        internal_api_key=internal_key,
        admin_api_key=admin_key,
        clock=clock,
        enable_background_tasks=False,
    )

    # Seed home, active Ring account, and linked camera
    now_ms = clock.now_ms()
    async with db.session() as session, session.begin():
        session.add(
            HomeRow(
                home_id="home_ring_clips",
                display_name="Eleanor's Home",
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
        )
        session.add(
            RingAccountRow(
                ring_account_id="acct_ring_01",
                home_id="home_ring_clips",
                auth_status="ACTIVE",
                access_token_enc=cipher.encrypt("ring_tok_123", aad="acct_ring_01").ciphertext_b64,
                refresh_token_enc=cipher.encrypt("ring_ref_123", aad="acct_ring_01").ciphertext_b64,
                token_kid="k1",
                token_version=1,
                expires_at_ms=now_ms + 3_600_000,
                last_refresh_at_ms=now_ms,
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
        )
        session.add(
            CameraRow(
                camera_id="cam_ring_clip",
                home_id="home_ring_clips",
                ring_account_id="acct_ring_01",
                room_name="Living Room",
                provider="ring_partner",
                power_source="wired",
                online_status="online",
                recording_access_enabled=True,
                created_at_ms=now_ms,
                updated_at_ms=now_ms,
            )
        )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        # 1. Deliver a Ring `recording_available` webhook for clip `ring_ev_clip_001`
        wh_body = json.dumps(
            {
                "meta": {"request_id": "req_clip_001", "account_id": "acct_ring_01"},
                "data": {
                    "id": "ring_ev_clip_001",
                    "type": "recording_available",
                    "attributes": {
                        "source": "cam_ring_clip",
                        "sub_type": "human",
                        "start": now_ms - 15_000,
                        "end": now_ms - 5_000,
                    },
                },
            }
        ).encode("utf-8")
        sig = hmac.new(hmac_secret.encode("utf-8"), wh_body, hashlib.sha256).hexdigest()
        wh_res = await api.post(
            "/webhooks/ring",
            content=wh_body,
            headers={"X-Signature": f"sha256={sig}", "Content-Type": "application/json"},
        )
        assert wh_res.status_code == 200
        assert wh_res.json()["job_id"] is not None

        # 2. Process the queued Ring clip with MultiHomeVisionRuntime
        runtime = MultiHomeVisionRuntime(
            db=db,
            engine=_PersonAlwaysEngine(),
            ring_client=ring_client,
            cipher=cipher,
            auth_config=auth_cfg,
            clock=clock,
        )
        summary = await runtime.process_one_job()
        assert summary is not None
        assert summary.frames_processed >= 4
        assert len(clip_download_calls) == 1

        # Verify durable AnalyzedMediaChunkRow is marked ANALYZED
        chunks_res = await api.get(
            "/v1/homes/home_ring_clips/analyzed-chunks",
            headers={"Authorization": f"Bearer {admin_key}"},
        )
        assert chunks_res.status_code == 200
        chunks = chunks_res.json()["chunks"]
        assert len(chunks) == 1
        assert chunks[0]["status"] == "ANALYZED"
        assert chunks[0]["source_kind"] == "ring_clip"
        assert chunks[0]["external_chunk_key"] == "ring_clip:cam_ring_clip:ring_ev_clip_001"
        assert chunks[0]["frames_analyzed"] >= 4
        assert chunks[0]["frames_with_person"] >= 4
        assert chunks[0]["persons_detected_max"] == 1
        assert "person detected" in chunks[0]["detection_summary"]

        # 3. Poll Ring history via `poll_ring_history_once` — should SKIP `ring_ev_clip_001` (already ANALYZED!)
        # and ONLY enqueue `ring_ev_clip_002`
        new_jobs = await runtime.poll_ring_history_once(home_id="home_ring_clips")
        assert len(new_jobs) == 1
        summary_2 = await runtime.process_one_job()
        assert summary_2 is not None
        assert summary_2.frames_processed >= 4

        # Second poll sees nothing new because both clips are now durably marked ANALYZED
        repeat_jobs = await runtime.poll_ring_history_once(home_id="home_ring_clips")
        assert repeat_jobs == []

        async with db.session() as session:
            all_chunks = list((await session.execute(select(AnalyzedMediaChunkRow))).scalars())
        assert len(all_chunks) == 2
        assert all(c.status == "ANALYZED" for c in all_chunks)

        await runtime.aclose()

    await ring_client.aclose()
    await db.dispose()


@pytest.mark.asyncio
async def test_fall_drill_captures_playable_multi_frame_sequence_and_phase3_camera_register() -> (
    None
):
    clock = SimulatedClock(start_ms=1_764_500_000_000)
    db = DatabaseManager("sqlite+aiosqlite:///:memory:")
    await db.create_schema()
    admin_key = "admin-playback-key"

    app = create_app(
        db=db,
        admin_api_key=admin_key,
        internal_api_key="internal-key",
        clock=clock,
        enable_background_tasks=False,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as api:
        headers = {"Authorization": f"Bearer {admin_key}"}

        # 1. Phase 3: Register a non-Ring LAN RTSP camera & Edge camera (zero vendor lock-in)
        reg1 = await api.post(
            "/v1/homes/home_playback/cameras/register",
            json={
                "room_name": "Living Room",
                "provider": "lan_rtsp",
                "power_source": "wired",
            },
            headers=headers,
        )
        assert reg1.status_code == 201
        assert reg1.json()["provider"] == "lan_rtsp"
        assert reg1.json()["video_only_enforced"] is True

        reg2 = await api.post(
            "/v1/homes/home_playback/cameras/register",
            json={
                "room_name": "Kitchen",
                "provider": "edge_device",
                "power_source": "wired",
            },
            headers=headers,
        )
        assert reg2.status_code == 201
        assert reg2.json()["provider"] == "edge_device"

        # 2. Run synthetic fall drill and verify multi-frame playable sequence + analyzed chunk ledger
        sim_res = await api.post(
            "/v1/homes/home_playback/simulate",
            json={"scenario": "fall_drill"},
            headers=headers,
        )
        assert sim_res.status_code == 200
        assert sim_res.json()["status"] == "DONE"

        # Verify analyzed_media_chunks recorded the drill as ANALYZED with incident_triggered=True
        ing_res = await api.get("/v1/homes/home_playback/ingestion", headers=headers)
        assert ing_res.status_code == 200
        ing = ing_res.json()
        assert ing["analyzed_chunk_counts"]["ANALYZED"] >= 1
        drill_chunk = ing["recent_analyzed_chunks"][0]
        assert drill_chunk["status"] == "ANALYZED"
        assert drill_chunk["incident_triggered"] is True
        assert drill_chunk["frames_analyzed"] >= 20

        # Verify incident list reports frame_count > 1
        inc_list_res = await api.get("/v1/homes/home_playback/incidents", headers=headers)
        assert inc_list_res.status_code == 200
        incidents = inc_list_res.json()["incidents"]
        assert len(incidents) == 1
        inc_id = incidents[0]["incident_id"]
        assert incidents[0]["frame_count"] >= 4

        # Verify dashboard incident detail returns full playable frame sequence & detection metadata
        detail_res = await api.get(f"/v1/homes/home_playback/incidents/{inc_id}", headers=headers)
        assert detail_res.status_code == 200
        detail = detail_res.json()
        assert len(detail["blurred_frames_b64"]) >= 4
        assert len(detail["frame_metadata"]) == len(detail["blurred_frames_b64"])
        phases = [m.get("phase") for m in detail["frame_metadata"]]
        assert "before_alert" in phases
        assert "alert_confirmed" in phases
        assert detail["detection_summary"]
        assert all("bbox" in m for m in detail["frame_metadata"])

        # Verify signed GET /ack/{token} also returns the exact same playable sequence (read-only!)
        token = app.state.ack_signer.sign(
            incident_id=inc_id,
            contact_id="contact_1",
            contact_name="Family Caregiver",
            now_ms=clock.now_ms(),
        )
        ack_view_res = await api.get(f"/ack/{token}")
        assert ack_view_res.status_code == 200
        ack_view = ack_view_res.json()
        assert ack_view["status"] == "OPEN"
        assert len(ack_view["blurred_frames_b64"]) >= 4
        assert len(ack_view["frame_metadata"]) == len(ack_view["blurred_frames_b64"])
        assert ack_view["detection_summary"]

    await db.dispose()
