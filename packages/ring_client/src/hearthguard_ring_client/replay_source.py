"""Deterministic video-only MP4 replay source with synthetic long-lie extension.

Uses PyAV (FFmpeg C bindings) to exercise the exact same video-only demux layer as
production RTSPS (ADR-003), guaranteeing zero audio packets are ever opened or decoded.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import av
import numpy as np
from numpy.typing import NDArray

from hearthguard_core.schemas import CameraProvider, FrameMetadata
from hearthguard_ring_client.source import SnapshotResult, VideoFrame, VideoOnlyViolationError


def detect_ir_night_mode(frame_bgr: NDArray[np.uint8], max_chroma_std: float = 4.5) -> bool:
    """Heuristic IR night-vision detector: grayscale/low-chroma Ring IR frames."""
    if frame_bgr.ndim != 3 or frame_bgr.shape[2] < 3:
        return True
    b = frame_bgr[:, :, 0].astype(np.float32)
    g = frame_bgr[:, :, 1].astype(np.float32)
    r = frame_bgr[:, :, 2].astype(np.float32)
    diff_bg = float(np.mean(np.abs(b - g)))
    diff_gr = float(np.mean(np.abs(g - r)))
    return (diff_bg + diff_gr) * 0.5 < max_chroma_std


class ReplayFileFrameSource:
    """Reads local MP4/video files deterministically with strict video-only enforcement.

    Supports synthetic long-lie tail extension (freezing the final frame with subtle
    deterministic sensor noise) so short academic clips can evaluate 60-120s DOWN_STATE
    and WATCH transitions.
    """

    def __init__(
        self,
        video_path: Path,
        *,
        camera_id: str,
        home_id: str,
        org_id: str = "family_default",
        extend_long_lie_sec: float = 0.0,
        noise_seed: int = 42,
        reject_container_with_audio: bool = False,
    ) -> None:
        self._video_path = Path(video_path)
        self._camera_id = camera_id
        self._home_id = home_id
        self._org_id = org_id
        self._extend_long_lie_sec = max(0.0, extend_long_lie_sec)
        self._noise_seed = noise_seed
        self._reject_container_with_audio = reject_container_with_audio
        self._last_frame: VideoFrame | None = None
        self.audio_packets_decoded: int = 0
        self.audio_streams_present_in_container: int = 0

    def iter_frames(
        self,
        *,
        target_fps: float = 5.0,
        start_timestamp_ms: int = 1_764_460_800_000,
    ) -> Iterator[VideoFrame]:
        if target_fps <= 0:
            raise ValueError("target_fps must be positive")

        min_interval_ms = round(1000.0 / target_fps)
        next_emit_ms = start_timestamp_ms
        emitted_index = 0
        last_bgr: NDArray[np.uint8] | None = None
        last_ts_ms = start_timestamp_ms

        with av.open(str(self._video_path), mode="r") as container:
            self.audio_streams_present_in_container = len(container.streams.audio)
            if self._reject_container_with_audio and self.audio_streams_present_in_container > 0:
                raise VideoOnlyViolationError(
                    f"Container {self._video_path.name} contains "
                    f"{self.audio_streams_present_in_container} audio stream(s)"
                )

            if not container.streams.video:
                raise ValueError(f"No video stream found in {self._video_path}")

            # Strictly open and demux ONLY the primary video stream (zero audio decode).
            video_stream = container.streams.video[0]
            time_base = float(video_stream.time_base) if video_stream.time_base else 1.0 / 30.0
            avg_rate = float(video_stream.average_rate) if video_stream.average_rate else 30.0

            for decoded_idx, frame in enumerate(container.decode(video_stream)):
                if frame.pts is not None:
                    rel_ms = round(frame.pts * time_base * 1000.0)
                else:
                    rel_ms = round((decoded_idx / avg_rate) * 1000.0)

                abs_ts_ms = start_timestamp_ms + max(0, rel_ms)
                if emitted_index > 0 and abs_ts_ms < next_emit_ms:
                    continue

                bgr = np.asarray(frame.to_ndarray(format="bgr24"), dtype=np.uint8)
                h, w = bgr.shape[:2]
                meta = FrameMetadata(
                    camera_id=self._camera_id,
                    home_id=self._home_id,
                    org_id=self._org_id,
                    timestamp_ms=abs_ts_ms,
                    width=w,
                    height=h,
                    frame_index=emitted_index,
                    is_ir_night=detect_ir_night_mode(bgr),
                    provider=CameraProvider.REPLAY_FILE,
                    has_audio=False,
                )
                vf = VideoFrame(image_bgr=bgr, metadata=meta)
                self._last_frame = vf
                last_bgr = bgr
                last_ts_ms = abs_ts_ms
                emitted_index += 1
                next_emit_ms = abs_ts_ms + min_interval_ms
                yield vf

        # Synthetic long-lie extension: freeze final frame with subtle realistic camera noise.
        if self._extend_long_lie_sec > 0.0 and last_bgr is not None:
            rng = np.random.default_rng(self._noise_seed)
            extra_frames = round(self._extend_long_lie_sec * target_fps)
            h, w = last_bgr.shape[:2]
            is_ir = detect_ir_night_mode(last_bgr)
            for step in range(1, extra_frames + 1):
                ts_ms = last_ts_ms + step * min_interval_ms
                noise = rng.integers(-2, 3, size=last_bgr.shape, dtype=np.int16)
                noisy = np.clip(last_bgr.astype(np.int16) + noise, 0, 255).astype(np.uint8)
                meta = FrameMetadata(
                    camera_id=self._camera_id,
                    home_id=self._home_id,
                    org_id=self._org_id,
                    timestamp_ms=ts_ms,
                    width=w,
                    height=h,
                    frame_index=emitted_index,
                    is_ir_night=is_ir,
                    provider=CameraProvider.REPLAY_FILE,
                    has_audio=False,
                )
                vf = VideoFrame(image_bgr=noisy, metadata=meta)
                self._last_frame = vf
                emitted_index += 1
                yield vf

    def fetch_snapshot(self, timestamp_ms: int) -> SnapshotResult:
        if self._last_frame is None:
            return SnapshotResult(frame=None, is_fresh=False, source_kind="replay")
        updated_meta = self._last_frame.metadata.model_copy(update={"timestamp_ms": timestamp_ms})
        return SnapshotResult(
            frame=VideoFrame(image_bgr=self._last_frame.image_bgr, metadata=updated_meta),
            is_fresh=True,
            source_kind="replay",
        )

    def close(self) -> None:
        self._last_frame = None
