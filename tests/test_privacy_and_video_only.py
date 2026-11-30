"""Tests for face blurring, video-only MP4 replay (CA §632), HMAC webhooks, PKCE, and license hygiene."""

from __future__ import annotations

import base64
import hashlib
import hmac
import itertools
from pathlib import Path

import cv2
import numpy as np
import pytest
from eval.synthetic_scenarios import write_synthetic_mp4_clip
from fastapi.testclient import TestClient
from scripts.fetch_models import APPROVED_MODELS, ApprovedModelSpec, validate_model_license_hygiene

from hearthguard_backend.app import create_app
from hearthguard_core.privacy import blur_faces_in_frame, encode_blurred_jpeg_b64
from hearthguard_core.schemas import (
    BoundingBox,
    CameraState,
    Keypoint,
    Pose17,
    TelemetryEvent,
    TelemetryEventType,
    TrackedPerson,
)
from hearthguard_ring_client.auth import (
    PartnerInitiatedPkceStrategy,
    RingAuthConfig,
    generate_pkce_pair,
    verify_ring_webhook_signature,
)
from hearthguard_ring_client.replay_source import ReplayFileFrameSource


def test_face_blurring_reduces_head_detail_without_mutating_input() -> None:
    rng = np.random.default_rng(7)
    frame = rng.integers(0, 255, size=(240, 320, 3), dtype=np.uint8)
    original_copy = frame.copy()

    kps = [Keypoint(x=0.5, y=0.5, confidence=0.9) for _ in range(17)]
    # Place facial keypoints around center-top (x=0.5, y=0.25)
    for idx in range(5):
        kps[idx] = Keypoint(x=0.50 + (idx - 2) * 0.01, y=0.25, confidence=0.95)
    person = TrackedPerson(
        track_id=1,
        bbox=BoundingBox(x1=0.40, y1=0.15, x2=0.60, y2=0.80),
        confidence=0.95,
        pose=Pose17(keypoints=tuple(kps)),
    )

    blurred = blur_faces_in_frame(frame, [person])
    # Caller frame untouched
    assert np.array_equal(frame, original_copy)

    # Sharpness (Laplacian variance) inside the actual blurred head box must drop >95%
    hbox = person.pose.head_box(person.bbox) if person.pose is not None else person.bbox
    y1, y2 = int(hbox.y1 * 240) + 1, int(hbox.y2 * 240) - 1
    x1, x2 = int(hbox.x1 * 320) + 1, int(hbox.x2 * 320) - 1
    face_orig = cv2.Laplacian(frame[y1:y2, x1:x2], cv2.CV_64F).var()
    face_blur = cv2.Laplacian(blurred[y1:y2, x1:x2], cv2.CV_64F).var()
    assert face_blur < face_orig * 0.05

    # Corner background pixels untouched
    assert np.array_equal(frame[0:20, 0:20], blurred[0:20, 0:20])

    # Base64 JPEG encoding round-trips cleanly
    b64 = encode_blurred_jpeg_b64(frame, [person], blur_faces=True)
    raw = base64.b64decode(b64)
    assert raw[:2] == b"\xff\xd8"


def test_mp4_replay_is_strictly_video_only_and_extends_long_lie(tmp_path: Path) -> None:
    mp4_path = tmp_path / "ir_test.mp4"
    write_synthetic_mp4_clip(mp4_path, duration_sec=2.0, fps=10, is_ir_night=True)

    source = ReplayFileFrameSource(
        mp4_path,
        camera_id="cam_test",
        home_id="home_demo",
        extend_long_lie_sec=3.0,
        reject_container_with_audio=True,
    )
    frames = list(source.iter_frames(target_fps=5.0, start_timestamp_ms=1_000_000))
    assert source.audio_packets_decoded == 0
    assert source.audio_streams_present_in_container == 0
    assert len(frames) >= 20  # ~2s real @ 5fps + 3s synthetic long-lie extension @ 5fps
    assert all(f.metadata.has_audio is False for f in frames)
    assert all(f.metadata.is_ir_night is True for f in frames)
    # Timestamps strictly increasing
    ts = [f.metadata.timestamp_ms for f in frames]
    assert all(b > a for a, b in itertools.pairwise(ts))

    snap = source.fetch_snapshot(timestamp_ms=2_000_000)
    assert snap.is_fresh and snap.frame is not None
    assert snap.frame.metadata.has_audio is False
    source.close()


def test_backend_webhook_hmac_verification_dedupe_and_telemetry_seam() -> None:
    secret = "test_super_secret_hmac_key"
    internal_key = "test_internal_worker_key"
    app = create_app(webhook_hmac_secret=secret, internal_api_key=internal_key)
    client = TestClient(app)

    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200

    body = b'{"request_id":"req_123","type":"motion_detected","attributes":{"sub_type":"human"}}'
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    assert verify_ring_webhook_signature(body, sig, secret)
    assert not verify_ring_webhook_signature(body + b" ", sig, secret)

    # Valid signature accepted
    r1 = client.post("/webhooks/ring", content=body, headers={"X-Signature": sig})
    assert r1.status_code == 200
    assert r1.json()["status"] == "accepted"

    # Duplicate request_id cleanly deduped
    r2 = client.post("/webhooks/ring", content=body, headers={"X-Signature": sig})
    assert r2.status_code == 200
    assert r2.json()["status"] == "duplicate_ignored"

    # Tampered body rejected with 401
    r3 = client.post("/webhooks/ring", content=body + b"tamper", headers={"X-Signature": sig})
    assert r3.status_code == 401

    # ADR-005 TelemetryEvent intake requires internal Bearer auth
    ev = TelemetryEvent(
        home_id="home_demo",
        camera_id="cam_living",
        room_name="living_room",
        timestamp_ms=1_000_000,
        event_type=TelemetryEventType.HEARTBEAT,
        camera_state=CameraState.IDLE,
    )
    rt_unauth = client.post("/v1/telemetry", json=ev.model_dump(mode="json"))
    assert rt_unauth.status_code == 401

    rt = client.post(
        "/v1/telemetry",
        json=ev.model_dump(mode="json"),
        headers={"Authorization": f"Bearer {internal_key}"},
    )
    assert rt.status_code == 202
    assert len(app.state.received_telemetry) == 1


def test_pkce_s256_and_model_license_hygiene() -> None:
    pkce = generate_pkce_pair()
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(pkce.code_verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert pkce.code_challenge == expected
    assert len(pkce.state) >= 32

    cfg = RingAuthConfig(
        client_id="cid",
        client_secret="csec",
        redirect_uri="https://app.example.com/auth/callback",
    )
    url = PartnerInitiatedPkceStrategy().build_authorize_url(cfg, pkce)
    assert "code_challenge_method=S256" in url
    assert pkce.state in url

    for spec in APPROVED_MODELS:
        validate_model_license_hygiene(spec)

    bad_spec = ApprovedModelSpec(
        name="rtmpose-s-aic-body8",
        onnx_filename="bad.onnx",
        source_checkpoint_url="https://example.com/aic.pth",
        license_code="Apache-2.0",
        dataset="AIC",
        input_wh=(192, 256),
    )
    with pytest.raises(ValueError, match="Disallowed"):
        validate_model_license_hygiene(bad_spec)
