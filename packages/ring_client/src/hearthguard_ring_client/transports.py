"""Video-only live stream transports (PyAV RTSPS primary + WHEP fallback), snapshot provider, and history poller.

Strict compliance with ADR-003 & CA Penal Code §632:
- PyAV passes `allowed_media_types="video"` to FFmpeg's C demuxer so audio streams are never opened.
- WHEP SDP offers omit/reject any `m=audio` line (`assert_sdp_video_only`).
- PowerAwareSnapshotProvider detects stale cloud thumbnails via SHA-256 comparison and falls back
  to a 1-keyframe RTSPS micro-probe ONLY on wired cameras (never draining battery cams).
"""

from __future__ import annotations

import asyncio
import hashlib
import io
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlencode, urlsplit, urlunsplit

import av
import cv2
import numpy as np
import structlog

from hearthguard_core.schemas import (
    CameraProvider,
    FrameMetadata,
    MotionTriggerEvent,
    PowerSource,
)
from hearthguard_ring_client.replay_source import detect_ir_night_mode
from hearthguard_ring_client.ring_partner import (
    RingPartnerClient,
    RtspsAuthStrategy,
    assert_sdp_video_only,
    redact_access_token_in_text,
)
from hearthguard_ring_client.source import SnapshotResult, VideoFrame

logger = structlog.get_logger(__name__)


def build_rtsps_open_spec(
    base_url: str,
    *,
    access_token: str,
    strategy: RtspsAuthStrategy,
    socket_timeout_us: int = 8_000_000,
) -> tuple[str, dict[str, str]]:
    """Construct RTSPS URL + FFmpeg PyAV options for the selected auth strategy.

    Enforces TCP interleaved transport, socket watchdogs, and `allowed_media_types="video"`.
    """
    options: dict[str, str] = {
        "rtsp_transport": "tcp",
        "stimeout": str(socket_timeout_us),
        "rw_timeout": str(socket_timeout_us),
        # Hard CA Penal Code §632 enforcement at FFmpeg C demuxer level (zero audio decode)
        "allowed_media_types": "video",
    }

    if strategy == RtspsAuthStrategy.BEARER_HEADER:
        options["headers"] = f"Authorization: Bearer {access_token}\r\n"
        return base_url, options

    if strategy == RtspsAuthStrategy.QUERY_TOKEN:
        parts = urlsplit(base_url)
        query = (
            f"{parts.query}&{urlencode({'access_token': access_token})}"
            if parts.query
            else urlencode({"access_token": access_token})
        )
        return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment)), options

    # RtspsAuthStrategy.BASIC_AUTH (token as bearer username or password — TODO(verify))
    parts = urlsplit(base_url)
    netloc = f"oauth:{access_token}@{parts.netloc}"
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc if "@" in parts.netloc else netloc,
            parts.path,
            parts.query,
            parts.fragment,
        )
    ), options


def build_video_only_whep_sdp_offer() -> str:
    """Minimal RFC 8829 video-only recvonly SDP offer template (strictly zero m=audio)."""
    sdp = "\r\n".join(
        [
            "v=0",
            "o=- 0 2 IN IP4 127.0.0.1",
            "s=HearthGuard-VideoOnly",
            "t=0 0",
            "m=video 9 UDP/TLS/RTP/SAVPF 96",
            "c=IN IP4 0.0.0.0",
            "a=recvonly",
            "a=rtpmap:96 H264/90000",
            "",
        ]
    )
    assert_sdp_video_only(sdp)
    return sdp


class PyAvRtspsTransport:
    """Video-only PyAV RTSPS live reader with C-level frame decimation and 1-keyframe micro-probe."""

    def __init__(
        self,
        *,
        camera_id: str,
        home_id: str,
        org_id: str = "family_default",
        auth_strategy: RtspsAuthStrategy = RtspsAuthStrategy.BEARER_HEADER,
        socket_timeout_sec: float = 8.0,
        max_reconnects: int = 3,
    ) -> None:
        self._camera_id = camera_id
        self._home_id = home_id
        self._org_id = org_id
        self._auth_strategy = auth_strategy
        self._socket_timeout_us = int(socket_timeout_sec * 1_000_000)
        self._max_reconnects = max_reconnects

    def grab_single_keyframe_sync(
        self,
        rtsps_url: str,
        access_token: str,
        timestamp_ms: int,
    ) -> VideoFrame | None:
        """Open RTSPS, decode exactly 1 IDR video keyframe (`skip_frame=NONKEY`), and close."""
        url, options = build_rtsps_open_spec(
            rtsps_url,
            access_token=access_token,
            strategy=self._auth_strategy,
            socket_timeout_us=self._socket_timeout_us,
        )
        with av.open(url, mode="r", options=options) as container:
            if not container.streams.video:
                return None
            vstream = container.streams.video[0]
            vstream.codec_context.skip_frame = "NONKEY"
            for frame in container.decode(vstream):
                bgr = np.asarray(frame.to_ndarray(format="bgr24"), dtype=np.uint8)
                h, w = bgr.shape[:2]
                return VideoFrame(
                    image_bgr=bgr,
                    metadata=FrameMetadata(
                        camera_id=self._camera_id,
                        home_id=self._home_id,
                        org_id=self._org_id,
                        timestamp_ms=timestamp_ms,
                        width=w,
                        height=h,
                        frame_index=0,
                        is_ir_night=detect_ir_night_mode(bgr),
                        provider=CameraProvider.RING_PARTNER,
                        has_audio=False,
                    ),
                )
        return None

    async def grab_single_keyframe(
        self,
        rtsps_url: str,
        access_token: str,
        timestamp_ms: int,
    ) -> VideoFrame | None:
        """Run blocking PyAV C network I/O on a worker thread so asyncio never stalls."""
        return await asyncio.to_thread(
            self.grab_single_keyframe_sync,
            rtsps_url,
            access_token,
            timestamp_ms,
        )

    def stream_frames_sync(
        self,
        rtsps_url: str,
        access_token: str,
        *,
        target_fps: float = 5.0,
        max_frames: int | None = None,
        decimation: Literal["NONREF", "NONKEY", "DEFAULT"] = "NONREF",
        clock_ms_fn: Callable[[], int] | None = None,
    ) -> list[VideoFrame]:
        """Synchronous bounded frame reader (executed in thread pool by async worker)."""
        url, options = build_rtsps_open_spec(
            rtsps_url,
            access_token=access_token,
            strategy=self._auth_strategy,
            socket_timeout_us=self._socket_timeout_us,
        )
        min_interval_ms = round(1000.0 / max(target_fps, 0.2))
        frames: list[VideoFrame] = []
        last_emit_ms = -1

        with av.open(url, mode="r", options=options) as container:
            if not container.streams.video:
                return frames
            vstream = container.streams.video[0]
            if decimation != "DEFAULT":
                vstream.codec_context.skip_frame = decimation
            time_base = float(vstream.time_base) if vstream.time_base else 1.0 / 30.0

            for idx, frame in enumerate(container.decode(vstream)):
                ts_ms = (
                    clock_ms_fn()
                    if clock_ms_fn is not None
                    else (
                        round(frame.pts * time_base * 1000) if frame.pts is not None else idx * 200
                    )
                )
                if last_emit_ms >= 0 and (ts_ms - last_emit_ms) < min_interval_ms:
                    continue
                bgr = np.asarray(frame.to_ndarray(format="bgr24"), dtype=np.uint8)
                h, w = bgr.shape[:2]
                frames.append(
                    VideoFrame(
                        image_bgr=bgr,
                        metadata=FrameMetadata(
                            camera_id=self._camera_id,
                            home_id=self._home_id,
                            org_id=self._org_id,
                            timestamp_ms=ts_ms,
                            width=w,
                            height=h,
                            frame_index=len(frames),
                            is_ir_night=detect_ir_night_mode(bgr),
                            provider=CameraProvider.RING_PARTNER,
                            has_audio=False,
                        ),
                    )
                )
                last_emit_ms = ts_ms
                if max_frames is not None and len(frames) >= max_frames:
                    break
        return frames


@dataclass
class PowerAwareSnapshotProvider:
    """WATCH-mode snapshot fetcher that detects stale cloud images & guards battery cameras.

    1. Tries `POST /v1/devices/{id}/media/image/download`.
    2. Compares frame hash against last returned frame to catch stale periodic cloud snapshots.
    3. If 404 or stale:
       - On WIRED cameras: falls back to a 1-keyframe RTSPS micro-probe (`<1.5s`).
       - On BATTERY cameras: refuses aggressive micro-probes to prevent 48h battery drain.
    """

    ring_client: RingPartnerClient
    rtsps_probe_fn: Callable[[str, str, int], Any] | None = None
    _last_hash_by_device: dict[str, str] = field(default_factory=dict)

    def _decode_jpeg_to_video_frame(
        self, raw_img: bytes, *, device_id: str, home_id: str, timestamp_ms: int
    ) -> VideoFrame | None:
        arr = np.frombuffer(raw_img, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None:
            return None
        h, w = bgr.shape[:2]
        return VideoFrame(
            image_bgr=np.asarray(bgr, dtype=np.uint8),
            metadata=FrameMetadata(
                camera_id=device_id,
                home_id=home_id,
                timestamp_ms=timestamp_ms,
                width=w,
                height=h,
                frame_index=0,
                is_ir_night=detect_ir_night_mode(np.asarray(bgr, dtype=np.uint8)),
                provider=CameraProvider.RING_PARTNER,
                has_audio=False,
            ),
        )

    async def fetch_watch_snapshot(
        self,
        *,
        access_token: str,
        device_id: str,
        home_id: str,
        power_source: PowerSource,
        timestamp_ms: int,
        component_id: str | None = None,
        allow_history_fallback: bool = True,
        force_live_probe: bool = False,
    ) -> SnapshotResult:
        stale_frame: VideoFrame | None = None
        raw_img = await self.ring_client.download_snapshot(
            access_token,
            device_id,
            timestamp_ms=timestamp_ms,
            component_id=component_id,
        )
        if raw_img:
            digest = hashlib.sha256(raw_img).hexdigest()
            prev_digest = self._last_hash_by_device.get(device_id)
            decoded = self._decode_jpeg_to_video_frame(
                raw_img, device_id=device_id, home_id=home_id, timestamp_ms=timestamp_ms
            )
            if decoded is not None:
                if digest != prev_digest:
                    self._last_hash_by_device[device_id] = digest
                    return SnapshotResult(
                        frame=decoded, is_fresh=True, source_kind="image_download"
                    )
                stale_frame = decoded
            logger.info("ring_snapshot_stale_detected", device_id=device_id)

        # Idle camera fallback (safe for BOTH wired and battery): pull snapshot from latest recorded event
        if raw_img is None and allow_history_fallback:
            try:
                events = await self.ring_client.get_history_events(access_token, device_id)
            except Exception as hist_exc:
                logger.info(
                    "ring_history_snapshot_lookup_failed",
                    device_id=device_id,
                    error=str(hist_exc),
                )
                events = []
            if events:
                latest = events[-1]
                cand_ts = (
                    min(latest.end_timestamp_ms, latest.timestamp_ms + 2_000)
                    if latest.end_timestamp_ms is not None
                    and latest.end_timestamp_ms > latest.timestamp_ms
                    else latest.timestamp_ms + 1_000
                )
                for ts_try in (cand_ts, latest.timestamp_ms):
                    try:
                        hist_img = await self.ring_client.download_snapshot(
                            access_token,
                            device_id,
                            timestamp_ms=ts_try,
                            component_id=component_id,
                        )
                    except Exception:
                        hist_img = None
                    if hist_img:
                        hist_digest = hashlib.sha256(hist_img).hexdigest()
                        prev_digest = self._last_hash_by_device.get(device_id)
                        decoded_hist = self._decode_jpeg_to_video_frame(
                            hist_img,
                            device_id=device_id,
                            home_id=home_id,
                            timestamp_ms=ts_try,
                        )
                        if decoded_hist is not None:
                            if hist_digest != prev_digest:
                                self._last_hash_by_device[device_id] = hist_digest
                                return SnapshotResult(
                                    frame=decoded_hist,
                                    is_fresh=True,
                                    source_kind="history_snapshot",
                                )
                            stale_frame = decoded_hist
                            logger.info("ring_history_snapshot_unchanged", device_id=device_id)
                            break

        # Fallback path: 1-keyframe RTSPS micro-probe ONLY for wired cameras (or manual dashboard probe)
        if power_source == PowerSource.BATTERY and not force_live_probe:
            logger.warning(
                "battery_camera_watch_micro_probe_skipped",
                device_id=device_id,
                reason="avoid_48h_battery_drain",
            )
            return SnapshotResult(frame=None, is_fresh=False, source_kind="battery_throttled")

        if self.rtsps_probe_fn is not None:
            rtsps_url = self.ring_client.build_rtsps_url(device_id, component_id=component_id)
            try:
                probed_frame = await self.rtsps_probe_fn(rtsps_url, access_token, timestamp_ms)
            except Exception as probe_exc:
                logger.info(
                    "ring_rtsps_micro_probe_failed",
                    device_id=device_id,
                    error=redact_access_token_in_text(str(probe_exc)),
                )
                probed_frame = None
            if probed_frame is not None:
                return SnapshotResult(
                    frame=probed_frame,
                    is_fresh=True,
                    source_kind="rtsps_micro_probe",
                )

        if force_live_probe and stale_frame is not None:
            return SnapshotResult(frame=stale_frame, is_fresh=False, source_kind="cached_snapshot")

        return SnapshotResult(frame=None, is_fresh=False, source_kind="unavailable")


def sample_event_snapshot_timestamps(
    start_ms: int,
    end_ms: int | None = None,
    *,
    now_ms: int | None = None,
    max_samples: int = 4,
) -> list[int]:
    """Choose evenly spaced past/completed timestamps inside a Ring event window `[start_ms, end_ms]`."""
    if start_ms <= 0 or max_samples <= 0:
        return []
    if end_ms is not None and end_ms > start_ms:
        eff_end = min(end_ms, start_ms + 20_000)
    elif now_ms is not None and now_ms > start_ms:
        eff_end = min(now_ms, start_ms + 12_000)
    else:
        eff_end = start_ms + 9_000
    if now_ms is not None:
        eff_end = min(eff_end, now_ms)

    span = eff_end - start_ms
    if span <= 2_000 or max_samples == 1:
        return [start_ms + max(0, min(1_000, span // 2))]

    inner_start = start_ms + min(1_000, span // 6)
    inner_end = max(inner_start, eff_end - min(1_000, span // 6))
    if inner_end <= inner_start:
        return [inner_start]

    step = (inner_end - inner_start) / max(1, max_samples - 1)
    timestamps: list[int] = []
    for idx in range(max_samples):
        ts = round(inner_start + idx * step)
        if not timestamps or ts > timestamps[-1]:
            timestamps.append(ts)
    return timestamps


async def fetch_event_snapshot_sequence(
    *,
    ring_client: RingPartnerClient,
    access_token: str,
    device_id: str,
    home_id: str,
    org_id: str = "family_default",
    start_ms: int,
    end_ms: int | None = None,
    now_ms: int | None = None,
    component_id: str | None = None,
    max_samples: int = 4,
) -> tuple[list[VideoFrame], float]:
    """Fetch a deduplicated multi-frame video-only snapshot sequence across an event window.

    Used when Ring `/media/video/download` returns 403/404/416 while `/media/image/download`
    is authorized and has recorded media at the event timestamps.
    """
    sample_ts_list = sample_event_snapshot_timestamps(
        start_ms, end_ms, now_ms=now_ms, max_samples=max_samples
    )
    frames: list[VideoFrame] = []
    seen_hashes: set[str] = set()
    total_bytes = 0

    for ts_ms in sample_ts_list:
        raw_img = await ring_client.download_snapshot(
            access_token,
            device_id,
            timestamp_ms=ts_ms,
            component_id=component_id,
        )
        if not raw_img:
            continue
        total_bytes += len(raw_img)
        digest = hashlib.sha256(raw_img).hexdigest()
        if digest in seen_hashes:
            continue
        arr = np.frombuffer(raw_img, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None or bgr.size == 0:
            continue
        seen_hashes.add(digest)
        bgr_u8 = np.asarray(bgr, dtype=np.uint8)
        h, w = bgr_u8.shape[:2]
        frames.append(
            VideoFrame(
                image_bgr=bgr_u8,
                metadata=FrameMetadata(
                    camera_id=device_id,
                    home_id=home_id,
                    org_id=org_id,
                    timestamp_ms=ts_ms,
                    width=w,
                    height=h,
                    frame_index=len(frames),
                    is_ir_night=detect_ir_night_mode(bgr_u8),
                    provider=CameraProvider.RING_PARTNER,
                    has_audio=False,
                ),
            )
        )

    egress_mb = round(total_bytes / (1024.0 * 1024.0), 4)
    return frames, egress_mb


def decode_clip_bytes_video_only(
    clip_bytes: bytes,
    *,
    camera_id: str,
    home_id: str,
    org_id: str = "family_default",
    base_timestamp_ms: int = 0,
    target_fps: float = 3.0,
    max_frames: int = 24,
    provider: CameraProvider = CameraProvider.RING_PARTNER,
) -> list[VideoFrame]:
    """Decode an in-memory MP4/H.264 clip strictly video-only (`allowed_media_types=video`).

    Enforces CA Penal Code §632 at the FFmpeg C demuxer level: audio streams are never opened
    or decoded. Decimates frames to `target_fps` (bounded to `max_frames`) to stay within
    CPU ONNX cost budgets.
    """
    if not clip_bytes:
        return []
    min_interval_ms = round(1000.0 / max(target_fps, 0.2))
    frames: list[VideoFrame] = []
    last_emit_offset_ms = -1
    buf = io.BytesIO(clip_bytes)

    with av.open(buf, mode="r", options={"allowed_media_types": "video"}) as container:
        if not container.streams.video:
            return frames
        vstream = container.streams.video[0]
        time_base = float(vstream.time_base) if vstream.time_base else 1.0 / 30.0
        for idx, frame in enumerate(container.decode(vstream)):
            offset_ms = (
                round(frame.pts * time_base * 1000)
                if frame.pts is not None
                else round(idx * (1000.0 / 15.0))
            )
            if last_emit_offset_ms >= 0 and (offset_ms - last_emit_offset_ms) < min_interval_ms:
                continue
            bgr = np.asarray(frame.to_ndarray(format="bgr24"), dtype=np.uint8)
            h, w = bgr.shape[:2]
            ts_ms = base_timestamp_ms + max(0, offset_ms)
            frames.append(
                VideoFrame(
                    image_bgr=bgr,
                    metadata=FrameMetadata(
                        camera_id=camera_id,
                        home_id=home_id,
                        org_id=org_id,
                        timestamp_ms=ts_ms,
                        width=w,
                        height=h,
                        frame_index=len(frames),
                        is_ir_night=detect_ir_night_mode(bgr),
                        provider=provider,
                        has_audio=False,
                    ),
                )
            )
            last_emit_offset_ms = offset_ms
            if len(frames) >= max_frames:
                break
    return frames


class HistoryEventPoller:
    """Fallback EventIngestSource polling `/v1/history/devices/{id}/events` if staging skips webhooks."""

    def __init__(self, ring_client: RingPartnerClient) -> None:
        self._client = ring_client
        self._high_water_ms_by_device: dict[str, int] = {}

    async def poll_human_triggers(
        self,
        *,
        access_token: str,
        device_id: str,
        home_id: str,
        org_id: str = "family_default",
    ) -> list[MotionTriggerEvent]:
        since_ms = self._high_water_ms_by_device.get(device_id)
        events = await self._client.get_history_events(access_token, device_id, since_ms=since_ms)
        triggers: list[MotionTriggerEvent] = []
        max_ts = since_ms or 0
        for ev in events:
            max_ts = max(max_ts, ev.timestamp_ms)
            is_human_tagged = (
                ev.event_type == "motion_detected" and ev.sub_type == "human"
            ) or ev.event_type == "person_detected"
            is_raw_history_motion = ev.event_type in (
                "motion",
                "ding",
                "recording_available",
                "video_available",
            ) and ev.sub_type in ("human", "motion", "")
            if is_human_tagged or is_raw_history_motion:
                triggers.append(
                    MotionTriggerEvent(
                        request_id=f"history:{ev.event_id}",
                        camera_id=device_id,
                        home_id=home_id,
                        org_id=org_id,
                        timestamp_ms=ev.timestamp_ms,
                        end_timestamp_ms=ev.end_timestamp_ms,
                        event_id=ev.event_id,
                        sub_type="human",
                        provider=CameraProvider.RING_PARTNER,
                    )
                )
        if max_ts > 0:
            self._high_water_ms_by_device[device_id] = max_ts
        return triggers

    async def poll_loop(
        self,
        *,
        access_token_fn: Callable[[], str],
        device_id: str,
        home_id: str,
        interval_sec: float = 5.0,
    ) -> AsyncIterator[MotionTriggerEvent]:
        while True:
            for trig in await self.poll_human_triggers(
                access_token=access_token_fn(),
                device_id=device_id,
                home_id=home_id,
            ):
                yield trig
            await asyncio.sleep(interval_sec)
