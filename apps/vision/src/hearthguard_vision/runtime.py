"""Multi-tenant production Vision Runtime Daemon (ONNX RTMDet+RTMPose + Ring RTSPS/Snapshots + Queue).

Connects Postgres `vision_jobs` (`FOR UPDATE SKIP LOCKED`), Ring OAuth token rotation,
video-only `PyAvRtspsTransport` / `PowerAwareSnapshotProvider`, `OnnxRtmPoseEngine`,
`VisionPipeline`, face-blurred `CameraLiveFrameRow` live previews, `HistoryEventPoller`,
and ADR-005 `TelemetryEvent` delivery into a single resilient runtime.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import math
import os
import signal
import socket
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import cv2
import httpx
import numpy as np
import structlog
from numpy.typing import NDArray
from sqlalchemy import delete, select

from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.config import CameraConfig, DetectionThresholds, HomeConfig
from hearthguard_core.crypto import TokenCipher, TokenCryptoError
from hearthguard_core.db.models import (
    AnalyzedMediaChunkRow,
    CameraLiveFrameRow,
    CameraRow,
    DeadManHeartbeatRow,
    HomeRow,
    IncidentRow,
    RingAccountRow,
    VisionJobRow,
)
from hearthguard_core.db.queue import JOB_PRIORITY_BACKFILL, DurableJobQueue
from hearthguard_core.db.session import DatabaseManager
from hearthguard_core.privacy import blur_faces_standalone_bgr
from hearthguard_core.schemas import (
    BoundingBox,
    CameraProvider,
    CameraState,
    FrameMetadata,
    Keypoint,
    ObjectDetection,
    Pose17,
    PowerSource,
    TelemetryEvent,
    TelemetryEventType,
    ZonePolygon,
)
from hearthguard_core.versions import get_vision_pipeline_version
from hearthguard_ring_client.auth import (
    RingAuthConfig,
    RingRefreshGrantRevokedError,
    RingUnauthorizedError,
)
from hearthguard_ring_client.ring_partner import (
    RingPartnerClient,
    RtspsAuthStrategy,
    StreamBudgetManager,
    redact_access_token_in_text,
)
from hearthguard_ring_client.source import VideoFrame
from hearthguard_ring_client.transports import (
    HistoryEventPoller,
    PowerAwareSnapshotProvider,
    PyAvRtspsTransport,
    decode_clip_bytes_video_only,
    fetch_event_snapshot_sequence,
)
from hearthguard_vision.geometry import ZoneClassifier
from hearthguard_vision.inference.base import (
    COCO_PERSON_ID,
    DetectorPoseEngine,
    FrameInferenceResult,
)
from hearthguard_vision.inference.vlm import SecondOpinionVerifier
from hearthguard_vision.overlay import encode_overlay_jpeg, render_pose_overlay_bgr
from hearthguard_vision.pipeline import VisionPipeline
from hearthguard_vision.reprocess_runner import execute_reprocess_home_day_job
from hearthguard_vision.worker import ProcessedJobSummary

logger = structlog.get_logger(__name__)

LIVE_FRAME_TTL_MS = 3_600_000  # 1 hour ephemeral single-slot preview TTL

TelemetrySinkFn = Callable[[TelemetryEvent], Awaitable[None]]
UsageSinkFn = Callable[[dict[str, Any]], Awaitable[None]]


class NoOpDetectorPoseEngine:
    """Zero-detection fallback engine used only when ONNX weights are absent in minimal dev envs."""

    model_name: str = "noop-fallback-engine"

    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        del frame_bgr, timestamp_ms
        return FrameInferenceResult(inference_ms=0.1, model_name=self.model_name)


def load_pose_engine_from_env(models_dir: Path | None = None) -> DetectorPoseEngine:
    """Load COCO-only `OnnxRtmPoseEngine` if weights exist, else fallback cleanly."""
    candidates: list[Path] = []
    if models_dir is not None:
        candidates.append(models_dir)
    env_dir = os.environ.get("HEARTHGUARD_MODELS_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.extend([Path("/app/models"), Path("models")])

    intra_threads = max(1, int(os.environ.get("ORT_INTRA_OP_NUM_THREADS", "2")))
    for directory in candidates:
        det_path = directory / "rtmdet_tiny_coco_640.onnx"
        pose_path = directory / "rtmpose_s_coco_256x192.onnx"
        if det_path.is_file() and pose_path.is_file():
            from hearthguard_vision.inference.onnx_rtm import OnnxRtmPoseEngine

            logger.info(
                "vision_onnx_models_loaded",
                det_path=str(det_path),
                pose_path=str(pose_path),
                intra_op_threads=intra_threads,
            )
            return OnnxRtmPoseEngine.from_onnx_files(
                det_path, pose_path, intra_op_threads=intra_threads
            )

    logger.warning(
        "vision_onnx_models_not_found_using_fallback",
        searched=[str(c) for c in candidates],
    )
    return NoOpDetectorPoseEngine()


def _make_synthetic_pose(
    *,
    cx: float,
    foot_y: float,
    height: float,
    torso_angle_deg: float,
    conf: float = 0.92,
) -> tuple[BoundingBox, Pose17]:
    """Synthesize normalized 17-keypoint COCO skeleton + bbox for deterministic pipeline drills."""
    rad = math.radians(torso_angle_deg)
    leg_len = height * 0.48
    torso_len = height * 0.34
    head_offset = height * 0.14
    ankle_y = min(0.98, max(0.08, foot_y))

    if abs(torso_angle_deg) >= 50.0:
        dir_x = 1.0 if torso_angle_deg >= 0 else -1.0
        body_y = min(0.95, max(0.10, foot_y - 0.02))
        hip_x, hip_y = cx, body_y
        sh_x = cx + dir_x * torso_len * math.sin(abs(rad))
        sh_y = body_y - torso_len * math.cos(abs(rad))
        head_x = sh_x + dir_x * head_offset * math.sin(abs(rad))
        head_y = sh_y - head_offset * math.cos(abs(rad))
        knee_x, knee_y = hip_x - dir_x * leg_len * 0.45, body_y + 0.01
        ankle_x, ankle_y = hip_x - dir_x * leg_len * 0.90, body_y + 0.015
    else:
        knee_y = ankle_y - leg_len * 0.5
        hip_x, hip_y = cx, ankle_y - leg_len
        sh_x = hip_x + torso_len * math.sin(rad)
        sh_y = hip_y - torso_len * math.cos(rad)
        head_x = sh_x + head_offset * math.sin(rad)
        head_y = sh_y - head_offset * math.cos(rad)
        knee_x, ankle_x = cx, cx

    def _kp(x: float, y: float) -> Keypoint:
        return Keypoint(x=min(0.999, max(0.001, x)), y=min(0.999, max(0.001, y)), confidence=conf)

    sw = 0.035 if abs(torso_angle_deg) < 50.0 else 0.02
    keypoints = (
        _kp(head_x, head_y),
        _kp(head_x - 0.008, head_y - 0.006),
        _kp(head_x + 0.008, head_y - 0.006),
        _kp(head_x - 0.014, head_y),
        _kp(head_x + 0.014, head_y),
        _kp(sh_x - sw, sh_y),
        _kp(sh_x + sw, sh_y),
        _kp(sh_x - sw * 1.2, (sh_y + hip_y) * 0.5),
        _kp(sh_x + sw * 1.2, (sh_y + hip_y) * 0.5),
        _kp(sh_x - sw * 1.1, hip_y),
        _kp(sh_x + sw * 1.1, hip_y),
        _kp(hip_x - sw * 0.8, hip_y),
        _kp(hip_x + sw * 0.8, hip_y),
        _kp(knee_x - sw * 0.7, knee_y),
        _kp(knee_x + sw * 0.7, knee_y),
        _kp(ankle_x - sw * 0.6, ankle_y),
        _kp(ankle_x + sw * 0.6, ankle_y),
    )
    xs = [k.x for k in keypoints]
    ys = [k.y for k in keypoints]
    bbox = BoundingBox(
        x1=max(0.0, min(xs) - 0.025),
        y1=max(0.0, min(ys) - 0.02),
        x2=min(1.0, max(xs) + 0.025),
        y2=min(1.0, max(ys) + 0.02),
    )
    return bbox, Pose17(keypoints=keypoints)


def _render_synthetic_room_bgr(
    *,
    width: int = 640,
    height: int = 360,
    pose: Pose17,
    scenario_label: str,
) -> NDArray[np.uint8]:
    """Render a clean architectural room background + human silhouette for live pipeline drills."""
    img = np.full((height, width, 3), (32, 38, 48), dtype=np.uint8)
    horizon_y = int(height * 0.42)
    img[horizon_y:, :] = (46, 54, 68)
    cv2.line(img, (0, horizon_y), (width, horizon_y), (75, 88, 108), 2)

    # Perspective floor tiles
    for gx in range(0, width + 1, 80):
        top_x = int(width * 0.5 + (gx - width * 0.5) * 0.45)
        cv2.line(img, (top_x, horizon_y), (gx, height), (56, 66, 82), 1)
    for gy_frac in (0.52, 0.65, 0.80, 0.94):
        gy = int(height * gy_frac)
        cv2.line(img, (0, gy), (width, gy), (56, 66, 82), 1)

    # Draw stylized human body silhouette underneath pose overlay
    kps = pose.keypoints
    head_px = (int(kps[0].x * width), int(kps[0].y * height))
    cv2.circle(img, head_px, 16, (185, 195, 210), -1)
    torso_pts = np.array(
        [
            [int(kps[5].x * width), int(kps[5].y * height)],
            [int(kps[6].x * width), int(kps[6].y * height)],
            [int(kps[12].x * width), int(kps[12].y * height)],
            [int(kps[11].x * width), int(kps[11].y * height)],
        ],
        dtype=np.int32,
    )
    cv2.fillConvexPoly(img, torso_pts, (130, 155, 190))
    cv2.putText(
        img,
        f"SIMULATION DRILL: {scenario_label}",
        (12, height - 12),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.48,
        (180, 200, 225),
        1,
        cv2.LINE_AA,
    )
    return img


class _ScriptedDrillEngine:
    """Deterministic pose engine used exclusively for `synthetic_demo` drill frames."""

    def __init__(self, detections_by_ts: dict[int, ObjectDetection]) -> None:
        self._by_ts = detections_by_ts

    def infer(self, frame_bgr: NDArray[np.uint8], timestamp_ms: int) -> FrameInferenceResult:
        del frame_bgr
        det = self._by_ts.get(timestamp_ms)
        return FrameInferenceResult(
            persons=[det] if det is not None else [],
            inference_ms=8.4,
            model_name="synthetic-drill-pose-engine",
        )


def build_synthetic_drill_sequence(
    *,
    camera_id: str,
    home_id: str,
    org_id: str,
    scenario: str,
    base_ts_ms: int,
) -> tuple[list[VideoFrame], DetectorPoseEngine]:
    """Generate deterministic `walk_through` or `fall_drill` frames + scripted detections."""
    frames: list[VideoFrame] = []
    dets_by_ts: dict[int, ObjectDetection] = {}

    if scenario == "fall_drill":
        # 1. Upright standing (0.0s .. 1.0s) -> 2. Rapid collapse (1.2s .. 1.8s) -> 3. Motionless floor lie (2.0s .. 9.0s)
        steps: list[tuple[int, float, float, float, float]] = []
        for idx in range(6):
            steps.append((idx * 200, 0.50, 0.82, 0.44, 3.0))
        steps.extend(
            [
                (1200, 0.51, 0.83, 0.36, 28.0),
                (1400, 0.52, 0.84, 0.24, 58.0),
                (1600, 0.53, 0.85, 0.16, 78.0),
            ]
        )
        for sec_idx in range(9, 46):
            steps.append((sec_idx * 200, 0.53, 0.85, 0.15, 82.0))
        label = "FALL DRILL (NO 911 AUTO-CALL)"
    else:
        steps = [(idx * 250, 0.32 + idx * 0.04, 0.82, 0.44, 4.0) for idx in range(10)]
        label = "WALK-THROUGH CHECK"

    for idx, (offset_ms, cx, foot_y, height_norm, angle_deg) in enumerate(steps):
        ts_ms = base_ts_ms + offset_ms
        bbox, pose = _make_synthetic_pose(
            cx=cx,
            foot_y=foot_y,
            height=height_norm,
            torso_angle_deg=angle_deg,
        )
        dets_by_ts[ts_ms] = ObjectDetection(
            class_id=COCO_PERSON_ID,
            class_name="person",
            confidence=0.94,
            bbox=bbox,
            pose=pose,
        )
        bgr = _render_synthetic_room_bgr(pose=pose, scenario_label=label)
        frames.append(
            VideoFrame(
                image_bgr=bgr,
                metadata=FrameMetadata(
                    camera_id=camera_id,
                    home_id=home_id,
                    org_id=org_id,
                    timestamp_ms=ts_ms,
                    width=640,
                    height=360,
                    frame_index=idx,
                    is_ir_night=False,
                    provider=CameraProvider.REPLAY_FILE,
                    has_audio=False,
                ),
            )
        )

    return frames, _ScriptedDrillEngine(dets_by_ts)


@dataclass
class _HomePipelineEntry:
    pipeline: VisionPipeline
    camera_updated_ms: dict[str, int]


def _parse_power_source(raw: str) -> PowerSource:
    for p in PowerSource:
        if p.value == raw:
            return p
    return PowerSource.UNKNOWN


def _parse_provider(raw: str) -> CameraProvider:
    for p in CameraProvider:
        if p.value == raw:
            return p
    return CameraProvider.RING_PARTNER


class MultiHomeVisionRuntime:
    """Production multi-home queue consumer + Ring RTSPS/Snapshot fetcher + ONNX pose runner."""

    def __init__(
        self,
        *,
        db: DatabaseManager,
        engine: DetectorPoseEngine,
        ring_client: RingPartnerClient,
        cipher: TokenCipher,
        auth_config: RingAuthConfig,
        backend_base_url: str | None = None,
        internal_api_key: str | None = None,
        telemetry_sink: TelemetrySinkFn | None = None,
        usage_sink: UsageSinkFn | None = None,
        http_client: httpx.AsyncClient | None = None,
        clock: Clock | None = None,
        worker_id: str | None = None,
        enable_debug_overlay: bool = False,
        vlm_delegate: SecondOpinionVerifier | None = None,
    ) -> None:
        self._db = db
        self._queue = DurableJobQueue(is_postgres=db.is_postgres)
        self._engine = engine
        self._vlm_delegate = vlm_delegate
        self._ring_client = ring_client
        self._cipher = cipher
        self._auth_config = auth_config
        self._backend_url = backend_base_url.rstrip("/") if backend_base_url else None
        self._internal_api_key = (
            internal_api_key
            if internal_api_key is not None
            else os.environ.get("HEARTHGUARD_INTERNAL_API_KEY", "")
        ).strip()
        self._telemetry_sink = telemetry_sink
        self._usage_sink = usage_sink
        self._owns_http = http_client is None
        self._http = http_client or httpx.AsyncClient(timeout=httpx.Timeout(15.0))
        self._clock: Clock = clock or SystemClock()
        self._worker_id = worker_id or f"vision-{socket.gethostname()}-{os.getpid()}"
        self._enable_debug_overlay = enable_debug_overlay
        self._budget = StreamBudgetManager()
        self._snapshot_providers: dict[str, PowerAwareSnapshotProvider] = {}
        self._history_poller = HistoryEventPoller(ring_client)
        self._homes: dict[str, _HomePipelineEntry] = {}
        self._pending_telemetry: deque[TelemetryEvent] = deque(maxlen=200)
        self._last_frame_ts_by_cam: dict[str, int] = {}
        self._token_cipher_ok: bool = True
        self.jobs_processed_total: int = 0

    def resolve_camera_incident(
        self, home_id: str, camera_id: str, resolution: str = "acknowledged"
    ) -> None:
        """Clear an in-memory camera INCIDENT state when acknowledged in Postgres."""
        entry = self._homes.get(home_id)
        if entry is None:
            return
        cam_rt = entry.pipeline.cameras.get(camera_id)
        if cam_rt is not None and cam_rt.state_machine.state == CameraState.INCIDENT:
            cam_rt.state_machine.resolve_incident(self._clock.now_ms(), resolution=resolution)

    @property
    def model_name(self) -> str:
        return str(
            getattr(self._engine, "_model_name", getattr(self._engine, "model_name", "onnx"))
        )

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    def _auth_headers(self) -> dict[str, str]:
        if not self._internal_api_key:
            return {}
        return {"Authorization": f"Bearer {self._internal_api_key}"}

    async def _sync_home_pipeline(self, home_id: str) -> VisionPipeline:
        """Load or hot-reload `HomeRow` + `CameraRow` configs from Postgres into `VisionPipeline`."""
        async with self._db.session() as session:
            home_row = await session.get(HomeRow, home_id)
            cam_rows = list(
                (
                    await session.execute(select(CameraRow).where(CameraRow.home_id == home_id))
                ).scalars()
            )
            open_inc_cams = set(
                (
                    await session.execute(
                        select(IncidentRow.camera_id).where(
                            IncidentRow.home_id == home_id,
                            IncidentRow.status == "OPEN",
                        )
                    )
                ).scalars()
            )

        home_thresh = (
            DetectionThresholds.model_validate_json(home_row.thresholds_json)
            if home_row is not None and home_row.thresholds_json.strip() not in ("", "{}")
            else DetectionThresholds()
        )
        cam_configs: list[CameraConfig] = []
        updated_map: dict[str, int] = {}
        for r in cam_rows:
            raw_zones = json.loads(r.zones_json) if r.zones_json else []
            zones = [ZonePolygon.model_validate(z) for z in raw_zones]
            cam_thresh = (
                DetectionThresholds.model_validate_json(r.thresholds_json)
                if r.thresholds_json.strip() not in ("", "{}")
                else home_thresh
            )
            cam_configs.append(
                CameraConfig(
                    camera_id=r.camera_id,
                    home_id=r.home_id,
                    org_id=r.org_id,
                    room_name=r.room_name,
                    provider=_parse_provider(r.provider),
                    power_source=_parse_power_source(r.power_source),
                    zones=zones,
                    thresholds=cam_thresh,
                )
            )
            updated_map[r.camera_id] = r.updated_at_ms

        home_cfg = HomeConfig(
            home_id=home_id,
            org_id=home_row.org_id if home_row is not None else "family_default",
            display_name=home_row.display_name if home_row is not None else home_id,
            timezone=home_row.timezone if home_row is not None else "America/Los_Angeles",
            blur_faces_default=home_row.blur_faces_default if home_row is not None else True,
            incident_retention_days=(
                home_row.incident_retention_days if home_row is not None else 30
            ),
            cameras=cam_configs,
            thresholds=home_thresh,
        )

        entry = self._homes.get(home_id)
        if entry is None:
            pipeline = VisionPipeline(home_cfg, self._engine)
            self._homes[home_id] = _HomePipelineEntry(
                pipeline=pipeline, camera_updated_ms=updated_map
            )
            return pipeline

        entry.pipeline.home_config = home_cfg
        pending_inc_cams = {
            ev.camera_id
            for ev in self._pending_telemetry
            if ev.home_id == home_id and ev.event_type == TelemetryEventType.INCIDENT_TRIGGERED
        }
        now_ms = self._clock.now_ms()
        for cam_cfg in cam_configs:
            cid = cam_cfg.camera_id
            prev_ts = entry.camera_updated_ms.get(cid)
            existing_rt = entry.pipeline.cameras.get(cid)
            if existing_rt is None:
                entry.pipeline.register_camera(cam_cfg)
            else:
                if prev_ts != updated_map[cid]:
                    # Hot-swap zones & room metadata while preserving calibration & active state machine
                    existing_rt.config = cam_cfg
                    existing_rt.zone_classifier = ZoneClassifier(
                        cam_cfg.zones, existing_rt.calibrator
                    )
                    existing_rt.state_machine.config = cam_cfg
                if (
                    existing_rt.state_machine.state == CameraState.INCIDENT
                    and cid not in open_inc_cams
                    and cid not in pending_inc_cams
                ):
                    existing_rt.state_machine.resolve_incident(
                        now_ms, resolution="db_synced_closed"
                    )
            entry.camera_updated_ms[cid] = updated_map[cid]

        return entry.pipeline

    def _is_ring_oauth_configured(self) -> bool:
        return (
            bool(self._auth_config.client_id.strip())
            and self._auth_config.client_id != "unconfigured_client_id"
            and bool(self._auth_config.client_secret.strip())
            and self._auth_config.client_secret != "unconfigured_client_secret"
        )

    async def _read_ring_access_token(self, ring_account_id: str) -> tuple[str, int]:
        """Decrypt active Ring access token from DB, rotating under advisory lock if expiring."""
        from hearthguard_backend.token_refresher import RefreshStatus, RingTokenRefresher

        refresher = RingTokenRefresher(
            db=self._db,
            cipher=self._cipher,
            ring_client=self._ring_client,
            auth_config=self._auth_config,
            clock=self._clock,
        )
        tok = await refresher.read_access_token(ring_account_id)
        if tok.auth_status != "ACTIVE":
            raise RingRefreshGrantRevokedError(
                f"Ring account '{ring_account_id}' status is {tok.auth_status}"
            )
        if tok.expires_at_ms <= self._clock.now_ms() + 60_000 and self._is_ring_oauth_configured():
            outcome = await refresher.refresh_account_locked(
                ring_account_id,
                force=False,
                expected_version=tok.token_version,
            )
            if (
                outcome.status in (RefreshStatus.ROTATED, RefreshStatus.ALREADY_ROTATED)
                and outcome.access_token
            ):
                return outcome.access_token, outcome.token_version
            if outcome.status == RefreshStatus.REVOKED_NEEDS_REAUTH:
                raise RingRefreshGrantRevokedError(
                    outcome.error or f"Ring account '{ring_account_id}' requires re-authentication"
                )
        return tok.access_token, tok.token_version

    async def _recover_ring_token_401(
        self, ring_account_id: str, failed_version: int
    ) -> str | None:
        from hearthguard_backend.token_refresher import RefreshStatus, RingTokenRefresher

        refresher = RingTokenRefresher(
            db=self._db,
            cipher=self._cipher,
            ring_client=self._ring_client,
            auth_config=self._auth_config,
            clock=self._clock,
        )
        current = await refresher.read_access_token(ring_account_id)
        if current.auth_status != "ACTIVE":
            return None
        if current.token_version > failed_version:
            return current.access_token
        if not self._is_ring_oauth_configured():
            return None
        outcome = await refresher.recover_after_401(
            ring_account_id, failed_token_version=failed_version
        )
        if outcome.status in (RefreshStatus.ROTATED, RefreshStatus.ALREADY_ROTATED):
            return outcome.access_token
        return None

    async def _fetch_live_frames_for_job(
        self,
        job: VisionJobRow,
    ) -> tuple[list[VideoFrame], str, float]:
        """Acquire video-only frames for `job`; returns `(frames, source_kind, rtsps_egress_mb)`."""
        async with self._db.session() as session:
            cam_row = await session.get(CameraRow, job.camera_id)

        if cam_row is None or not cam_row.ring_account_id:
            return [], "unlinked_camera", 0.0

        ring_account_id = cam_row.ring_account_id
        power_source = _parse_power_source(cam_row.power_source)
        comp_ids = json.loads(cam_row.component_ids_json) if cam_row.component_ids_json else []
        # Official Ring Partner API: `components` / `component_id` is only needed on multi-lens devices
        comp_id = str(comp_ids[0]) if len(comp_ids) > 1 else None
        payload: dict[str, Any] = json.loads(job.payload_json) if job.payload_json else {}
        is_manual_probe = str(payload.get("requested_by") or "") == "dashboard_probe"

        try:
            access_token, token_ver = await self._read_ring_access_token(ring_account_id)
            self._token_cipher_ok = True
        except TokenCryptoError as exc:
            self._token_cipher_ok = False
            logger.error(
                "vision_ring_token_crypto_mismatch",
                camera_id=job.camera_id,
                ring_account_id=ring_account_id,
                configured_primary_kid=self._cipher.primary_kid,
                error=str(exc),
                note="Ensure HEARTHGUARD_TOKEN_ENCRYPTION_KEYS matches between hearthguard-backend and hearthguard-vision.",
            )
            return [], "token_key_mismatch", 0.0
        except RingRefreshGrantRevokedError as exc:
            logger.warning(
                "vision_ring_token_needs_reauth",
                camera_id=job.camera_id,
                ring_account_id=ring_account_id,
                error=str(exc),
            )
            return [], "token_needs_reauth", 0.0
        except KeyError as exc:
            logger.warning(
                "vision_ring_account_missing",
                camera_id=job.camera_id,
                ring_account_id=ring_account_id,
                error=str(exc),
            )
            return [], "ring_account_missing", 0.0
        except Exception as exc:
            logger.warning(
                "vision_ring_token_unavailable",
                camera_id=job.camera_id,
                ring_account_id=ring_account_id,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            return [], f"token_error:{type(exc).__name__}", 0.0

        now_ms = self._clock.now_ms()

        async def _try_download_ring_clip(tok: str, tok_ver: int) -> tuple[list[VideoFrame], float]:
            """Download and strictly video-only decode a Ring recorded clip for this event window."""
            start_raw = payload.get("start_timestamp_ms") or payload.get("timestamp")
            end_raw = payload.get("end_timestamp_ms") or payload.get("end_timestamp")
            start_ms = (
                int(start_raw) if isinstance(start_raw, (int, float)) and start_raw > 0 else 0
            )
            end_ms = int(end_raw) if isinstance(end_raw, (int, float)) and end_raw > 0 else 0

            if start_ms <= 0:
                try:
                    hist_events = await self._ring_client.get_history_events(tok, job.camera_id)
                except Exception:
                    hist_events = []
                if hist_events:
                    latest = hist_events[-1]
                    start_ms = latest.timestamp_ms
                    end_ms = latest.end_timestamp_ms or (latest.timestamp_ms + 12_000)

            if start_ms <= 0:
                start_ms = max(0, now_ms - 12_000)
            if end_ms <= start_ms:
                end_ms = start_ms + 12_000
            # Bound clip window to 20s to protect CPU & egress COGS
            end_ms = min(end_ms, start_ms + 20_000)

            clip_bytes: bytes | None = None
            try:
                clip_bytes = await self._ring_client.download_clip(
                    tok,
                    job.camera_id,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    component_id=comp_id,
                )
            except RingUnauthorizedError:
                refreshed_tok = await self._recover_ring_token_401(ring_account_id, tok_ver)
                if refreshed_tok:
                    with contextlib.suppress(Exception):
                        clip_bytes = await self._ring_client.download_clip(
                            refreshed_tok,
                            job.camera_id,
                            start_ms=start_ms,
                            end_ms=end_ms,
                            component_id=comp_id,
                        )
            except Exception as clip_exc:
                logger.info(
                    "vision_ring_clip_download_fallback",
                    camera_id=job.camera_id,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    error=str(clip_exc),
                )
                return [], 0.0

            if not clip_bytes:
                return [], 0.0

            try:
                decoded_frames = await asyncio.to_thread(
                    decode_clip_bytes_video_only,
                    clip_bytes,
                    camera_id=job.camera_id,
                    home_id=job.home_id,
                    org_id=cam_row.org_id,
                    base_timestamp_ms=start_ms,
                    target_fps=3.0,
                    max_frames=24,
                    provider=CameraProvider.RING_PARTNER,
                )
            except Exception as decode_exc:
                logger.warning(
                    "vision_ring_clip_decode_failed",
                    camera_id=job.camera_id,
                    bytes_len=len(clip_bytes),
                    error=str(decode_exc),
                )
                return [], 0.0

            egress_mb = round(len(clip_bytes) / (1024.0 * 1024.0), 4)
            return decoded_frames, egress_mb

        # 0. Dedicated Ring recorded clip analysis job (e.g. from webhook recording_available or history poller)
        if job.job_type == "ring_clip":
            clip_frames, clip_mb = await _try_download_ring_clip(access_token, token_ver)
            if clip_frames:
                return clip_frames, "ring_clip", clip_mb

        # 1. Primary path for motion_human: bounded video-only RTSPS burst (~3.5s @ 5fps)
        if job.job_type == "motion_human" and self._budget.acquire_stream(job.home_id):
            try:
                rtsps_url = self._ring_client.build_rtsps_url(job.camera_id, component_id=comp_id)
                for strategy in (
                    self._ring_client.rtsps_auth_strategy,
                    RtspsAuthStrategy.QUERY_TOKEN,
                ):
                    transport = PyAvRtspsTransport(
                        camera_id=job.camera_id,
                        home_id=job.home_id,
                        org_id=cam_row.org_id,
                        auth_strategy=strategy,
                        socket_timeout_sec=6.0,
                    )
                    try:
                        frames = await asyncio.to_thread(
                            transport.stream_frames_sync,
                            rtsps_url,
                            access_token,
                            target_fps=5.0,
                            max_frames=18,
                            clock_ms_fn=self._clock.now_ms,
                        )
                        if frames:
                            egress_mb = round(len(frames) * 0.036, 3)
                            return frames, "rtsps_live", egress_mb
                    except Exception as rtsps_exc:
                        logger.info(
                            "vision_rtsps_attempt_fallback",
                            camera_id=job.camera_id,
                            strategy=strategy.value,
                            error=redact_access_token_in_text(str(rtsps_exc)),
                        )
            finally:
                self._budget.release_stream(job.home_id)

        # 1b. Secondary path for motion_human when RTSPS unavailable: download & decode recorded Ring clip
        if job.job_type == "motion_human" and cam_row.recording_access_enabled:
            clip_frames, clip_mb = await _try_download_ring_clip(access_token, token_ver)
            if clip_frames:
                return clip_frames, "ring_clip", clip_mb

        # 1c. Event-window multi-snapshot sampling for motion_human / ring_clip when MP4 clip download is 403/unavailable
        if job.job_type in ("motion_human", "ring_clip"):
            ev_start_raw = payload.get("start_timestamp_ms") or payload.get("timestamp")
            ev_end_raw = payload.get("end_timestamp_ms") or payload.get("end_timestamp")
            ev_start_ms = (
                int(ev_start_raw)
                if isinstance(ev_start_raw, (int, float)) and ev_start_raw > 0
                else 0
            )
            ev_end_ms = (
                int(ev_end_raw) if isinstance(ev_end_raw, (int, float)) and ev_end_raw > 0 else None
            )
            has_elapsed_window = ev_start_ms > 0 and (
                (ev_end_ms is not None and ev_end_ms > ev_start_ms)
                or (now_ms - ev_start_ms) >= 3_000
            )
            if has_elapsed_window:
                try:
                    snap_seq, snap_mb = await fetch_event_snapshot_sequence(
                        ring_client=self._ring_client,
                        access_token=access_token,
                        device_id=job.camera_id,
                        home_id=job.home_id,
                        org_id=cam_row.org_id,
                        start_ms=ev_start_ms,
                        end_ms=ev_end_ms,
                        now_ms=now_ms,
                        component_id=comp_id,
                        max_samples=4,
                    )
                except RingUnauthorizedError:
                    refreshed = await self._recover_ring_token_401(ring_account_id, token_ver)
                    if refreshed:
                        with contextlib.suppress(Exception):
                            snap_seq, snap_mb = await fetch_event_snapshot_sequence(
                                ring_client=self._ring_client,
                                access_token=refreshed,
                                device_id=job.camera_id,
                                home_id=job.home_id,
                                org_id=cam_row.org_id,
                                start_ms=ev_start_ms,
                                end_ms=ev_end_ms,
                                now_ms=self._clock.now_ms(),
                                component_id=comp_id,
                                max_samples=4,
                            )
                    else:
                        snap_seq, snap_mb = [], 0.0
                except Exception as seq_exc:
                    logger.info(
                        "vision_event_snapshot_sequence_fallback",
                        camera_id=job.camera_id,
                        start_ms=ev_start_ms,
                        error=str(seq_exc),
                    )
                    snap_seq, snap_mb = [], 0.0
                if snap_seq:
                    return snap_seq, "event_snapshots", snap_mb

        # 2. Power-aware snapshot path (primary for snapshot_watch; automatic fallback for motion_human/ring_clip)
        async def _multi_strategy_keyframe_probe(
            rtsps_url: str, tok: str, ts_ms: int
        ) -> VideoFrame | None:
            seen: set[RtspsAuthStrategy] = set()
            for strat in (self._ring_client.rtsps_auth_strategy, RtspsAuthStrategy.QUERY_TOKEN):
                if strat in seen:
                    continue
                seen.add(strat)
                probe_tx = PyAvRtspsTransport(
                    camera_id=job.camera_id,
                    home_id=job.home_id,
                    org_id=cam_row.org_id,
                    auth_strategy=strat,
                    socket_timeout_sec=5.0,
                )
                try:
                    vf = await probe_tx.grab_single_keyframe(rtsps_url, tok, ts_ms)
                    if vf is not None:
                        return vf
                except Exception as tx_exc:
                    logger.info(
                        "vision_rtsps_micro_probe_strategy_failed",
                        camera_id=job.camera_id,
                        strategy=strat.value,
                        error=redact_access_token_in_text(str(tx_exc)),
                    )
            return None

        provider = self._snapshot_providers.get(job.camera_id)
        if provider is None:
            provider = PowerAwareSnapshotProvider(
                ring_client=self._ring_client,
                rtsps_probe_fn=_multi_strategy_keyframe_probe,
            )
            self._snapshot_providers[job.camera_id] = provider
        else:
            provider.rtsps_probe_fn = _multi_strategy_keyframe_probe

        try:
            snap = await provider.fetch_watch_snapshot(
                access_token=access_token,
                device_id=job.camera_id,
                home_id=job.home_id,
                power_source=power_source,
                timestamp_ms=now_ms,
                component_id=comp_id,
                force_live_probe=is_manual_probe,
            )
        except RingUnauthorizedError:
            refreshed = await self._recover_ring_token_401(ring_account_id, token_ver)
            if not refreshed:
                return [], "unauthorized", 0.0
            try:
                snap = await provider.fetch_watch_snapshot(
                    access_token=refreshed,
                    device_id=job.camera_id,
                    home_id=job.home_id,
                    power_source=power_source,
                    timestamp_ms=self._clock.now_ms(),
                    component_id=comp_id,
                    force_live_probe=is_manual_probe,
                )
            except httpx.HTTPStatusError as http_exc:
                return [], f"ring_http_{http_exc.response.status_code}", 0.0
        except httpx.HTTPStatusError as http_exc:
            logger.warning(
                "vision_snapshot_http_error",
                camera_id=job.camera_id,
                status_code=http_exc.response.status_code,
                body=http_exc.response.text[:200],
            )
            return [], f"ring_http_{http_exc.response.status_code}", 0.0

        if snap.frame is not None:
            return [snap.frame], snap.source_kind, 0.05
        return [], snap.source_kind, 0.0

    async def process_one_job(
        self,
        *,
        max_created_at_ms: int | None = None,
        max_priority: int | None = None,
    ) -> ProcessedJobSummary | None:
        """Claim and execute one runnable `vision_jobs` row (`max_created_at_ms` supports stale-only fallback)."""
        now_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            if max_created_at_ms is not None:
                stmt = select(VisionJobRow).where(
                    VisionJobRow.status == "PENDING",
                    VisionJobRow.available_at_ms <= now_ms,
                    VisionJobRow.created_at_ms <= max_created_at_ms,
                )
                if max_priority is not None:
                    stmt = stmt.where(VisionJobRow.priority <= max_priority)
                stmt = stmt.order_by(
                    VisionJobRow.priority.asc(), VisionJobRow.created_at_ms.asc()
                ).limit(1)
                if self._db.is_postgres:
                    stmt = stmt.with_for_update(skip_locked=True)
                job = (await session.execute(stmt)).scalar_one_or_none()
                if job is not None:
                    job.status = "PROCESSING"
                    job.locked_by = self._worker_id
                    job.locked_at_ms = now_ms
                    job.attempts += 1
                    await session.flush()
            else:
                job = await self._queue.claim_next_job(
                    session,
                    worker_id=self._worker_id,
                    now_ms=now_ms,
                    max_priority=max_priority,
                )
            if job is None:
                return None

        try:
            summary, diag_note = await self._execute_claimed_job(job)
        except Exception as exc:
            logger.exception(
                "vision_runtime_job_failed", job_id=job.job_id, camera_id=job.camera_id
            )
            async with self._db.session() as session, session.begin():
                await self._queue.fail_job(
                    session, job_id=job.job_id, error=str(exc), now_ms=self._clock.now_ms()
                )
            raise

        done_ms = self._clock.now_ms()
        async with self._db.session() as session, session.begin():
            await self._queue.complete_job(session, job_id=job.job_id, now_ms=done_ms)
            if diag_note is not None:
                row = await session.get(VisionJobRow, job.job_id)
                if row is not None:
                    row.last_error = diag_note
        self.jobs_processed_total += 1
        return summary

    @staticmethod
    def _build_chunk_key(job: VisionJobRow, payload: dict[str, Any]) -> str:
        event_id = str(payload.get("event_id") or payload.get("request_id") or "").strip()
        if event_id:
            return f"ring_clip:{job.camera_id}:{event_id}"[:192]
        return f"job:{job.job_id}"[:192]

    @staticmethod
    def _summarize_chunk_detection(
        *,
        frames_analyzed: int,
        frames_with_person: int,
        max_persons: int,
        final_state: str,
        emitted: list[TelemetryEvent],
        source_kind: str,
        diag_note: str | None,
    ) -> str:
        if frames_analyzed <= 0:
            return diag_note or f"No video frames available ({source_kind})."
        inc_ev = next(
            (e for e in emitted if e.event_type == TelemetryEventType.INCIDENT_TRIGGERED), None
        )
        if inc_ev is not None:
            det_summary = str(inc_ev.details.get("detection_summary") or "").strip()
            if det_summary:
                return f"Analyzed {frames_analyzed} frames - {det_summary}"
            return (
                f"Analyzed {frames_analyzed} frames - Safety alert triggered "
                f"({inc_ev.down_tier.value})."
            )
        near_miss = any(e.event_type == TelemetryEventType.NEAR_MISS for e in emitted)
        if near_miss:
            return (
                f"Analyzed {frames_analyzed} frames - Possible slip/recovery detected "
                f"(person stood back up; logged as near-miss)."
            )
        if frames_with_person > 0:
            plural = "person" if max_persons == 1 else "people"
            return (
                f"Analyzed {frames_analyzed} frames - {max_persons} {plural} detected across "
                f"{frames_with_person} frame(s); normal activity (state: {final_state})."
            )
        return f"Analyzed {frames_analyzed} frames - Empty room, no alerts (state: {final_state})."

    async def _upsert_analyzed_chunk(
        self,
        *,
        home_id: str,
        camera_id: str,
        job_id: str | None,
        external_chunk_key: str,
        source_kind: str,
        status: str,
        chunk_started_at_ms: int | None,
        chunk_ended_at_ms: int | None,
        frames_analyzed: int = 0,
        frames_with_person: int = 0,
        persons_detected_max: int = 0,
        avg_inference_ms: float = 0.0,
        final_camera_state: str = "IDLE",
        incident_triggered: bool = False,
        detection_summary: str = "",
        events_list: list[str] | None = None,
        error_message: str | None = None,
        now_ms: int,
        analyzed_at_ms: int | None = None,
    ) -> None:
        """Create or update a durable `analyzed_media_chunks` record."""
        async with self._db.session() as session, session.begin():
            if await session.get(HomeRow, home_id) is None:
                return
            existing = (
                await session.execute(
                    select(AnalyzedMediaChunkRow).where(
                        AnalyzedMediaChunkRow.external_chunk_key == external_chunk_key
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                session.add(
                    AnalyzedMediaChunkRow(
                        chunk_id=str(uuid4()),
                        home_id=home_id,
                        camera_id=camera_id,
                        job_id=job_id,
                        external_chunk_key=external_chunk_key[:192],
                        source_kind=source_kind[:32],
                        status=status[:24],
                        chunk_started_at_ms=chunk_started_at_ms,
                        chunk_ended_at_ms=chunk_ended_at_ms,
                        frames_analyzed=frames_analyzed,
                        frames_with_person=frames_with_person,
                        persons_detected_max=persons_detected_max,
                        avg_inference_ms=round(avg_inference_ms, 2),
                        final_camera_state=final_camera_state[:24],
                        incident_triggered=incident_triggered,
                        detection_summary=detection_summary,
                        events_json=json.dumps(events_list or []),
                        error_message=error_message,
                        pipeline_version=get_vision_pipeline_version(),
                        created_at_ms=now_ms,
                        analyzed_at_ms=analyzed_at_ms,
                    )
                )
            else:
                existing.job_id = job_id or existing.job_id
                existing.source_kind = source_kind[:32]
                existing.status = status[:24]
                if chunk_started_at_ms is not None:
                    existing.chunk_started_at_ms = chunk_started_at_ms
                if chunk_ended_at_ms is not None:
                    existing.chunk_ended_at_ms = chunk_ended_at_ms
                existing.frames_analyzed = frames_analyzed
                existing.frames_with_person = frames_with_person
                existing.persons_detected_max = persons_detected_max
                existing.avg_inference_ms = round(avg_inference_ms, 2)
                existing.final_camera_state = final_camera_state[:24]
                existing.incident_triggered = incident_triggered
                existing.detection_summary = detection_summary
                existing.events_json = json.dumps(events_list or [])
                existing.error_message = error_message
                existing.pipeline_version = get_vision_pipeline_version()
                if analyzed_at_ms is not None:
                    existing.analyzed_at_ms = analyzed_at_ms

    async def _drain_live_jobs_before_backfill(self, *, max_jobs: int = 3) -> int:
        """Process any waiting higher-priority live jobs before continuing backfill clips."""
        drained = 0
        for _ in range(max_jobs):
            async with self._db.session() as session:
                has_live = await self._queue.has_higher_priority_pending(
                    session,
                    priority_lt=JOB_PRIORITY_BACKFILL,
                    now_ms=self._clock.now_ms(),
                )
            if not has_live:
                break
            summary = await self.process_one_job(max_priority=JOB_PRIORITY_BACKFILL - 1)
            if summary is None:
                break
            drained += 1
        return drained

    async def _execute_claimed_job(
        self, job: VisionJobRow
    ) -> tuple[ProcessedJobSummary, str | None]:
        if job.job_type == "reprocess_home_day":
            return await execute_reprocess_home_day_job(
                db=self._db,
                engine=self._engine,
                ring_client=self._ring_client,
                read_token_fn=self._read_ring_access_token,
                recover_401_fn=self._recover_ring_token_401,
                clock=self._clock,
                job=job,
                vlm_delegate=self._vlm_delegate,
                drain_live_jobs_fn=self._drain_live_jobs_before_backfill,
            )

        pipeline = await self._sync_home_pipeline(job.home_id)
        payload: dict[str, Any] = json.loads(job.payload_json) if job.payload_json else {}
        chunk_key = self._build_chunk_key(job, payload)
        start_now_ms = self._clock.now_ms()
        raw_start = payload.get("start_timestamp_ms") or payload.get("timestamp")
        raw_end = payload.get("end_timestamp_ms") or payload.get("end_timestamp")
        chunk_start_ms = (
            int(raw_start)
            if isinstance(raw_start, (int, float)) and raw_start > 0
            else start_now_ms
        )
        chunk_end_ms = int(raw_end) if isinstance(raw_end, (int, float)) and raw_end > 0 else None

        await self._upsert_analyzed_chunk(
            home_id=job.home_id,
            camera_id=job.camera_id,
            job_id=job.job_id,
            external_chunk_key=chunk_key,
            source_kind=job.job_type,
            status="ANALYZING",
            chunk_started_at_ms=chunk_start_ms,
            chunk_ended_at_ms=chunk_end_ms,
            now_ms=start_now_ms,
        )

        # Ensure camera is registered even if webhook arrived for a freshly added camera ID
        if job.camera_id not in pipeline.cameras:
            pipeline.register_camera(
                CameraConfig(
                    camera_id=job.camera_id,
                    home_id=job.home_id,
                    org_id=pipeline.home_config.org_id,
                    room_name=str(payload.get("room_name") or job.camera_id),
                )
            )
        runtime = pipeline.cameras[job.camera_id]

        emitted: list[TelemetryEvent] = []
        source_kind = job.job_type
        egress_mb = 0.0
        diag_note: str | None = None
        max_count = 0
        frames_with_person = 0

        try:
            if job.job_type == "synthetic_demo":
                scenario = str(payload.get("scenario") or "walk_through")
                prev_cam_ts = self._last_frame_ts_by_cam.get(job.camera_id, 0)
                base_ts = max(self._clock.now_ms(), prev_cam_ts + 1_000)
                emitted.extend(runtime.state_machine.on_motion_trigger(base_ts, "human"))
                frames, drill_engine = build_synthetic_drill_sequence(
                    camera_id=job.camera_id,
                    home_id=job.home_id,
                    org_id=pipeline.home_config.org_id,
                    scenario=scenario,
                    base_ts_ms=base_ts,
                )
                source_kind = f"drill:{scenario}"
                orig_engine = pipeline._engine
                pipeline._engine = drill_engine
                try:
                    (
                        overlay_b64,
                        last_count,
                        max_count,
                        frames_with_person,
                        last_ms,
                        total_ms,
                        frame_events,
                    ) = self._run_frames_sync(
                        pipeline=pipeline,
                        camera_id=job.camera_id,
                        frames=frames,
                        from_watch_poll=False,
                    )
                finally:
                    pipeline._engine = orig_engine
                emitted.extend(frame_events)
            else:
                if job.job_type in ("motion_human", "ring_clip"):
                    ev_ts = int(
                        payload.get("start_timestamp_ms")
                        or payload.get("timestamp")
                        or self._clock.now_ms()
                    )
                    emitted.extend(runtime.state_machine.on_motion_trigger(ev_ts, "human"))
                frames, source_kind, egress_mb = await self._fetch_live_frames_for_job(job)
                if not frames:
                    if source_kind == "token_key_mismatch":
                        diag_note = (
                            "Cannot decrypt Ring OAuth token (token_key_mismatch). "
                            "Set identical HEARTHGUARD_TOKEN_ENCRYPTION_KEYS on hearthguard-vision "
                            "and hearthguard-backend (or re-link Ring if an ephemeral key was used)."
                        )
                    elif source_kind == "token_needs_reauth":
                        diag_note = (
                            "Ring account requires re-authentication (token_needs_reauth). "
                            "Re-link your Ring account from the Ring app or Overview."
                        )
                    elif source_kind == "ring_account_missing":
                        diag_note = (
                            "Linked Ring account record was not found (ring_account_missing). "
                            "Re-sync or re-link your Ring account."
                        )
                    elif source_kind == "unauthorized":
                        diag_note = (
                            "Ring rejected the access token (unauthorized). "
                            "Re-link your Ring account or verify RING_CLIENT_ID/RING_CLIENT_SECRET."
                        )
                    else:
                        diag_note = (
                            f"No frame available from Ring ({source_kind}). "
                            "Use 'Live Stream (WebRTC)' or trigger motion in front of the camera."
                        )
                (
                    overlay_b64,
                    last_count,
                    max_count,
                    frames_with_person,
                    last_ms,
                    total_ms,
                    frame_events,
                ) = await asyncio.to_thread(
                    self._run_frames_sync,
                    pipeline=pipeline,
                    camera_id=job.camera_id,
                    frames=frames,
                    from_watch_poll=(job.job_type == "snapshot_watch"),
                    preview_only=(source_kind == "cached_snapshot"),
                    normalize_clip_timestamps=(source_kind in ("ring_clip", "event_snapshots")),
                )
                emitted.extend(frame_events)
        except Exception as exc:
            err_now_ms = self._clock.now_ms()
            await self._upsert_analyzed_chunk(
                home_id=job.home_id,
                camera_id=job.camera_id,
                job_id=job.job_id,
                external_chunk_key=chunk_key,
                source_kind=source_kind,
                status="FAILED",
                chunk_started_at_ms=chunk_start_ms,
                chunk_ended_at_ms=chunk_end_ms,
                error_message=str(exc)[:500],
                detection_summary=f"Analysis failed: {exc}",
                now_ms=err_now_ms,
                analyzed_at_ms=err_now_ms,
            )
            raise

        now_ms = self._clock.now_ms()
        # Deliver ADR-005 telemetry (including INCIDENT_TRIGGERED) BEFORE persisting live overlay so
        # /dashboard never displays a phantom INCIDENT badge before /incidents records the incident.
        await self._deliver_telemetry_and_usage(
            home_id=job.home_id,
            org_id=pipeline.home_config.org_id,
            camera_id=job.camera_id,
            events=emitted,
            frames_count=len(frames),
            total_infer_ms=total_ms,
            egress_mb=egress_mb,
            is_snapshot=(
                source_kind
                in {"image_download", "history_snapshot", "cached_snapshot", "rtsps_micro_probe"}
            ),
            overlay_b64=overlay_b64,
            camera_state=runtime.state_machine.state.value,
            person_count=last_count,
            last_infer_ms=last_ms,
        )

        if overlay_b64 is not None:
            await self._persist_live_overlay(
                camera_id=job.camera_id,
                home_id=job.home_id,
                camera_state=runtime.state_machine.state.value,
                person_count=last_count,
                inference_ms=last_ms,
                source_kind=source_kind,
                overlay_jpeg_b64=overlay_b64,
                now_ms=now_ms,
            )

        chunk_status = "ANALYZED" if len(frames) > 0 else "NO_MEDIA"
        avg_infer = (total_ms / len(frames)) if frames else 0.0
        inc_triggered = any(e.event_type == TelemetryEventType.INCIDENT_TRIGGERED for e in emitted)
        summary_text = self._summarize_chunk_detection(
            frames_analyzed=len(frames),
            frames_with_person=frames_with_person,
            max_persons=max_count,
            final_state=runtime.state_machine.state.value,
            emitted=emitted,
            source_kind=source_kind,
            diag_note=diag_note,
        )
        await self._upsert_analyzed_chunk(
            home_id=job.home_id,
            camera_id=job.camera_id,
            job_id=job.job_id,
            external_chunk_key=chunk_key,
            source_kind=source_kind,
            status=chunk_status,
            chunk_started_at_ms=frames[0].metadata.timestamp_ms if frames else chunk_start_ms,
            chunk_ended_at_ms=frames[-1].metadata.timestamp_ms
            if frames
            else (chunk_end_ms or now_ms),
            frames_analyzed=len(frames),
            frames_with_person=frames_with_person,
            persons_detected_max=max_count,
            avg_inference_ms=avg_infer,
            final_camera_state=runtime.state_machine.state.value,
            incident_triggered=inc_triggered,
            detection_summary=summary_text,
            events_list=sorted({e.event_type.value for e in emitted}),
            error_message=diag_note if chunk_status == "NO_MEDIA" else None,
            now_ms=now_ms,
            analyzed_at_ms=now_ms,
        )

        # Schedule follow-up WATCH snapshot poll if camera settled into WATCH
        if job.job_type != "synthetic_demo" and runtime.state_machine.state == CameraState.WATCH:
            poll_ms = now_ms + round(runtime.state_machine.watch_poll_interval_sec * 1000)
            await self._enqueue_deduped_followup(
                home_id=job.home_id,
                camera_id=job.camera_id,
                job_type="snapshot_watch",
                available_at_ms=poll_ms,
                now_ms=now_ms,
            )

        return (
            ProcessedJobSummary(
                job_id=job.job_id,
                camera_id=job.camera_id,
                frames_processed=len(frames),
                events_emitted=len(emitted),
                final_camera_state=runtime.state_machine.state.value,
            ),
            diag_note,
        )

    async def ingest_single_bgr_frame(
        self,
        *,
        home_id: str,
        camera_id: str,
        frame_bgr: NDArray[np.uint8],
        source_kind: str = "whep_live_capture",
    ) -> dict[str, Any]:
        """Run ONNX pose inference + mandatory face-blur on a live video-only frame and persist preview."""
        pipeline = await self._sync_home_pipeline(home_id)
        if camera_id not in pipeline.cameras:
            pipeline.register_camera(
                CameraConfig(
                    camera_id=camera_id,
                    home_id=home_id,
                    org_id=pipeline.home_config.org_id,
                    room_name=camera_id,
                )
            )
        runtime = pipeline.cameras[camera_id]
        now_ms = self._clock.now_ms()
        h, w = frame_bgr.shape[:2]
        vf = VideoFrame(
            image_bgr=frame_bgr,
            metadata=FrameMetadata(
                camera_id=camera_id,
                home_id=home_id,
                org_id=pipeline.home_config.org_id,
                timestamp_ms=now_ms,
                width=w,
                height=h,
                frame_index=0,
                provider=CameraProvider.RING_PARTNER,
                has_audio=False,
            ),
        )
        (
            overlay_b64,
            person_count,
            max_count,
            frames_with_person,
            infer_ms,
            total_ms,
            emitted,
        ) = await asyncio.to_thread(
            self._run_frames_sync,
            pipeline=pipeline,
            camera_id=camera_id,
            frames=[vf],
            from_watch_poll=False,
        )
        await self._deliver_telemetry_and_usage(
            home_id=home_id,
            org_id=pipeline.home_config.org_id,
            camera_id=camera_id,
            events=emitted,
            frames_count=1,
            total_infer_ms=total_ms,
            egress_mb=0.04,
            is_snapshot=True,
            overlay_b64=overlay_b64,
            camera_state=runtime.state_machine.state.value,
            person_count=person_count,
            last_infer_ms=infer_ms,
        )
        if overlay_b64 is not None:
            await self._persist_live_overlay(
                camera_id=camera_id,
                home_id=home_id,
                camera_state=runtime.state_machine.state.value,
                person_count=person_count,
                inference_ms=infer_ms,
                source_kind=source_kind,
                overlay_jpeg_b64=overlay_b64,
                now_ms=now_ms,
            )
        await self._upsert_analyzed_chunk(
            home_id=home_id,
            camera_id=camera_id,
            job_id=None,
            external_chunk_key=f"live:{camera_id}:{now_ms}:{uuid4().hex[:6]}",
            source_kind=source_kind,
            status="ANALYZED",
            chunk_started_at_ms=now_ms,
            chunk_ended_at_ms=now_ms,
            frames_analyzed=1,
            frames_with_person=frames_with_person,
            persons_detected_max=max_count,
            avg_inference_ms=infer_ms,
            final_camera_state=runtime.state_machine.state.value,
            incident_triggered=any(
                e.event_type == TelemetryEventType.INCIDENT_TRIGGERED for e in emitted
            ),
            detection_summary=self._summarize_chunk_detection(
                frames_analyzed=1,
                frames_with_person=frames_with_person,
                max_persons=max_count,
                final_state=runtime.state_machine.state.value,
                emitted=emitted,
                source_kind=source_kind,
                diag_note=None,
            ),
            events_list=sorted({e.event_type.value for e in emitted}),
            now_ms=now_ms,
            analyzed_at_ms=now_ms,
        )
        return {
            "camera_id": camera_id,
            "camera_state": runtime.state_machine.state.value,
            "person_count": person_count,
            "inference_ms": round(infer_ms, 2),
            "source_kind": source_kind,
            "overlay_jpeg_b64": overlay_b64,
            "updated_at_ms": now_ms,
        }

    def _run_frames_sync(
        self,
        *,
        pipeline: VisionPipeline,
        camera_id: str,
        frames: list[VideoFrame],
        from_watch_poll: bool,
        preview_only: bool = False,
        normalize_clip_timestamps: bool = False,
    ) -> tuple[str | None, int, int, int, float, float, list[TelemetryEvent]]:
        from hearthguard_vision.pipeline import CameraPipelineResult

        runtime = pipeline.cameras[camera_id]
        emitted: list[TelemetryEvent] = []
        last_overlay_b64: str | None = None
        last_person_count = 0
        max_person_count = 0
        frames_with_person = 0
        last_infer_ms = 0.0
        total_infer_ms = 0.0

        # For recorded Ring clips arriving slightly after a live snapshot, shift the entire clip
        # forward minimally so exact inter-frame `dt` deltas are preserved and fall detection runs.
        ts_shift_ms = 0
        if normalize_clip_timestamps and frames:
            prev_ts = self._last_frame_ts_by_cam.get(camera_id, 0)
            first_ts = frames[0].metadata.timestamp_ms
            if prev_ts > 0 and first_ts <= prev_ts:
                ts_shift_ms = (prev_ts - first_ts) + 100

        for idx, vf in enumerate(frames):
            eff_vf = vf
            if ts_shift_ms > 0:
                eff_vf = VideoFrame(
                    image_bgr=vf.image_bgr,
                    metadata=vf.metadata.model_copy(
                        update={"timestamp_ms": vf.metadata.timestamp_ms + ts_shift_ms}
                    ),
                )
            prev_ts = self._last_frame_ts_by_cam.get(camera_id, 0)
            is_backward_ts = prev_ts > 0 and eff_vf.metadata.timestamp_ms <= prev_ts
            if preview_only or is_backward_ts:
                inf = pipeline._engine.infer(eff_vf.image_bgr, eff_vf.metadata.timestamp_ms)
                res = CameraPipelineResult(
                    camera_id=camera_id,
                    timestamp_ms=eff_vf.metadata.timestamp_ms,
                    inference=inf,
                )
                last_person_count = len(inf.persons)
            else:
                self._last_frame_ts_by_cam[camera_id] = eff_vf.metadata.timestamp_ms
                res = pipeline.process_frame(eff_vf, from_watch_poll=from_watch_poll)
                emitted.extend(res.events)
                last_person_count = len(res.tracks)

            if last_person_count > 0:
                frames_with_person += 1
                max_person_count = max(max_person_count, last_person_count)

            last_infer_ms = res.inference.inference_ms
            total_infer_ms += res.inference.inference_ms
            if idx == len(frames) - 1:
                base_bgr = (
                    blur_faces_standalone_bgr(eff_vf.image_bgr)
                    if (not res.tracks and pipeline.home_config.blur_faces_default)
                    else eff_vf.image_bgr
                )
                overlay_bgr = render_pose_overlay_bgr(
                    base_bgr,
                    res,
                    camera_state=runtime.state_machine.state,
                    zones=runtime.config.zones,
                    blur_faces=pipeline.home_config.blur_faces_default,
                )
                jpeg_bytes = encode_overlay_jpeg(overlay_bgr, quality=78)
                last_overlay_b64 = base64.b64encode(jpeg_bytes).decode("ascii")

        return (
            last_overlay_b64,
            last_person_count,
            max_person_count,
            frames_with_person,
            last_infer_ms,
            total_infer_ms,
            emitted,
        )

    async def _persist_live_overlay(
        self,
        *,
        camera_id: str,
        home_id: str,
        camera_state: str,
        person_count: int,
        inference_ms: float,
        source_kind: str,
        overlay_jpeg_b64: str,
        now_ms: int,
    ) -> None:
        async with self._db.session() as session, session.begin():
            if await session.get(CameraRow, camera_id) is None:
                return
            existing = await session.get(CameraLiveFrameRow, camera_id)
            expires_ms = now_ms + LIVE_FRAME_TTL_MS
            if existing is None:
                session.add(
                    CameraLiveFrameRow(
                        camera_id=camera_id,
                        home_id=home_id,
                        camera_state=camera_state,
                        person_count=person_count,
                        inference_ms=round(inference_ms, 2),
                        source_kind=source_kind[:32],
                        overlay_jpeg_b64=overlay_jpeg_b64,
                        updated_at_ms=now_ms,
                        expires_at_ms=expires_ms,
                    )
                )
            else:
                existing.home_id = home_id
                existing.camera_state = camera_state
                existing.person_count = person_count
                existing.inference_ms = round(inference_ms, 2)
                existing.source_kind = source_kind[:32]
                existing.overlay_jpeg_b64 = overlay_jpeg_b64
                existing.updated_at_ms = now_ms
                existing.expires_at_ms = expires_ms

            await session.execute(
                delete(CameraLiveFrameRow).where(CameraLiveFrameRow.expires_at_ms < now_ms)
            )

    async def flush_pending_telemetry(self) -> int:
        """Deliver buffered ADR-005 telemetry events FIFO so transient backend outages never drop incidents."""
        delivered = 0
        if not self._pending_telemetry:
            return 0

        if self._telemetry_sink is not None:
            while self._pending_telemetry:
                ev = self._pending_telemetry[0]
                await self._telemetry_sink(ev)
                self._pending_telemetry.popleft()
                delivered += 1
            return delivered

        if not self._backend_url:
            self._pending_telemetry.clear()
            return 0

        headers = self._auth_headers()
        while self._pending_telemetry:
            ev = self._pending_telemetry[0]
            try:
                resp = await self._http.post(
                    f"{self._backend_url}/v1/telemetry",
                    json=ev.model_dump(mode="json"),
                    headers=headers,
                )
                resp.raise_for_status()
            except Exception as exc:
                logger.error(
                    "vision_telemetry_delivery_failed",
                    backend_url=self._backend_url,
                    event_type=ev.event_type.value,
                    camera_id=ev.camera_id,
                    pending_count=len(self._pending_telemetry),
                    error_type=type(exc).__name__,
                    error=str(exc),
                )
                raise
            self._pending_telemetry.popleft()
            delivered += 1
        return delivered

    async def _deliver_telemetry_and_usage(
        self,
        *,
        home_id: str,
        org_id: str,
        camera_id: str,
        events: list[TelemetryEvent],
        frames_count: int,
        total_infer_ms: float,
        egress_mb: float,
        is_snapshot: bool,
        overlay_b64: str | None,
        camera_state: str,
        person_count: int,
        last_infer_ms: float,
    ) -> None:
        usage_payload: dict[str, Any] = {
            "home_id": home_id,
            "org_id": org_id,
            "inference_frames": frames_count,
            "inference_cpu_ms": round(total_infer_ms),
            "rtsps_egress_mb": egress_mb,
            "snapshot_fetches": 1 if (is_snapshot and frames_count > 0) else 0,
        }

        if events:
            self._pending_telemetry.extend(events)

        if self._telemetry_sink is not None:
            await self.flush_pending_telemetry()
            if self._usage_sink is not None and frames_count > 0:
                await self._usage_sink(usage_payload)
            return

        if not self._backend_url:
            self._pending_telemetry.clear()
            return

        await self.flush_pending_telemetry()

        headers = self._auth_headers()
        if frames_count > 0:
            usage_resp = await self._http.post(
                f"{self._backend_url}/v1/internal/usage",
                json=usage_payload,
                headers=headers,
            )
            if usage_resp.status_code not in (200, 202, 404):
                usage_resp.raise_for_status()

        if self._enable_debug_overlay and overlay_b64 is not None:
            await self._http.post(
                f"{self._backend_url}/debug/frame/{camera_id}",
                content=base64.b64decode(overlay_b64),
                headers={
                    **headers,
                    "Content-Type": "image/jpeg",
                    "X-Camera-State": camera_state,
                    "X-Person-Count": str(person_count),
                    "X-Inference-Ms": f"{last_infer_ms:.2f}",
                },
            )

    async def _enqueue_deduped_followup(
        self,
        *,
        home_id: str,
        camera_id: str,
        job_type: str,
        available_at_ms: int,
        now_ms: int,
    ) -> None:
        async with self._db.session() as session, session.begin():
            existing = (
                await session.execute(
                    select(VisionJobRow.job_id).where(
                        VisionJobRow.camera_id == camera_id,
                        VisionJobRow.job_type == job_type,
                        VisionJobRow.status.in_(("PENDING", "PROCESSING")),
                    )
                )
            ).first()
            if existing is None:
                await self._queue.enqueue_job(
                    session,
                    home_id=home_id,
                    camera_id=camera_id,
                    job_type=job_type,
                    payload={"scheduled_by": self._worker_id},
                    now_ms=now_ms,
                    available_at_ms=available_at_ms,
                )

    async def record_heartbeat(self) -> None:
        """Persist `hearthguard-vision` deadman liveness directly in DB (and optional HTTP)."""
        now_ms = self._clock.now_ms()
        details = {
            "worker_id": self._worker_id,
            "model_name": self.model_name,
            "vision_pipeline_version": get_vision_pipeline_version(),
            "jobs_processed": self.jobs_processed_total,
            "homes_loaded": len(self._homes),
            "token_cipher_ok": self._token_cipher_ok,
            "pending_telemetry": len(self._pending_telemetry),
        }
        async with self._db.session() as session, session.begin():
            row = await session.get(DeadManHeartbeatRow, "hearthguard-vision")
            if row is None:
                session.add(
                    DeadManHeartbeatRow(
                        service_name="hearthguard-vision",
                        last_heartbeat_ms=now_ms,
                        external_ping_ok=True,
                        details_json=json.dumps(details),
                    )
                )
            else:
                row.last_heartbeat_ms = now_ms
                row.details_json = json.dumps(details)

    async def poll_ring_history_once(
        self,
        *,
        home_id: str | None = None,
        lookback_ms: int = 1_800_000,
    ) -> list[str]:
        """Poll Ring `/v1/history/devices/{id}/events`, skip already-analyzed clips, and enqueue new clips.

        Returns list of newly enqueued `job_id`s.
        """
        enqueued_job_ids: list[str] = []
        async with self._db.session() as session:
            stmt = (
                select(CameraRow, RingAccountRow)
                .join(
                    RingAccountRow,
                    CameraRow.ring_account_id == RingAccountRow.ring_account_id,
                )
                .where(
                    RingAccountRow.auth_status == "ACTIVE",
                    CameraRow.online_status == "online",
                )
            )
            if home_id is not None:
                stmt = stmt.where(CameraRow.home_id == home_id)
            cam_rows = list((await session.execute(stmt)).all())

        for cam, acct in cam_rows:
            try:
                tok, _ = await self._read_ring_access_token(acct.ring_account_id)
                self._token_cipher_ok = True
                triggers = await self._history_poller.poll_human_triggers(
                    access_token=tok,
                    device_id=cam.camera_id,
                    home_id=cam.home_id,
                    org_id=cam.org_id,
                )
            except TokenCryptoError as exc:
                self._token_cipher_ok = False
                logger.warning(
                    "vision_history_poll_token_key_mismatch",
                    camera_id=cam.camera_id,
                    ring_account_id=acct.ring_account_id,
                    configured_primary_kid=self._cipher.primary_kid,
                    error=str(exc),
                )
                continue
            except Exception as exc:
                logger.debug(
                    "vision_history_poll_skipped",
                    camera_id=cam.camera_id,
                    error=str(exc),
                )
                continue

            now_ms = self._clock.now_ms()
            fresh_cutoff_ms = now_ms - lookback_ms
            async with self._db.session() as session, session.begin():
                for trig in triggers:
                    if trig.timestamp_ms < fresh_cutoff_ms:
                        continue
                    event_key = trig.event_id or trig.request_id
                    chunk_key = f"ring_clip:{cam.camera_id}:{event_key}"[:192]
                    already = (
                        await session.execute(
                            select(AnalyzedMediaChunkRow.chunk_id).where(
                                AnalyzedMediaChunkRow.external_chunk_key == chunk_key,
                                AnalyzedMediaChunkRow.status == "ANALYZED",
                            )
                        )
                    ).scalar_one_or_none()
                    if already is not None:
                        continue
                    accepted, job_id = await self._queue.dedupe_and_enqueue_webhook(
                        session,
                        request_id=trig.request_id,
                        provider="ring_history_poll",
                        event_type="recording_available",
                        camera_id=cam.camera_id,
                        home_id=cam.home_id,
                        job_type="ring_clip",
                        payload={
                            "event_id": event_key,
                            "timestamp": trig.timestamp_ms,
                            "start_timestamp_ms": trig.timestamp_ms,
                            "end_timestamp_ms": trig.end_timestamp_ms,
                            "sub_type": "human",
                        },
                        now_ms=now_ms,
                    )
                    if accepted and job_id is not None:
                        enqueued_job_ids.append(job_id)
        return enqueued_job_ids

    async def run_forever(
        self,
        *,
        stop_event: asyncio.Event,
        poll_interval_sec: float = 0.5,
        heartbeat_interval_sec: float = 25.0,
        enable_history_poller: bool = True,
        history_poll_interval_sec: float = 20.0,
    ) -> None:
        """Run queue consumer + heartbeat + Ring history clip poller until `stop_event`."""
        await self.record_heartbeat()
        last_hb = self._clock.now_ms()
        last_hist = self._clock.now_ms()

        while not stop_event.is_set():
            try:
                did_work = await self.process_one_job()
            except Exception:
                did_work = None

            now_ms = self._clock.now_ms()
            if self._pending_telemetry:
                with contextlib.suppress(Exception):
                    await self.flush_pending_telemetry()

            if now_ms - last_hb >= round(heartbeat_interval_sec * 1000):
                try:
                    await self.record_heartbeat()
                except Exception as exc:
                    logger.warning("vision_heartbeat_failed", error=str(exc))
                last_hb = now_ms

            if enable_history_poller and now_ms - last_hist >= round(
                history_poll_interval_sec * 1000
            ):
                try:
                    await self.poll_ring_history_once()
                except Exception as exc:
                    logger.warning("vision_history_poller_failed", error=str(exc))
                last_hist = now_ms

            if did_work is None:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=poll_interval_sec)
                except TimeoutError:
                    continue


def _resolve_backend_url_from_env() -> str:
    explicit = os.environ.get("HEARTHGUARD_BACKEND_URL", "").strip()
    if explicit:
        return explicit
    public_api = os.environ.get("HEARTHGUARD_PUBLIC_API_URL", "").strip()
    if public_api:
        return public_api
    if os.environ.get("FLY_APP_NAME", "").strip():
        backend_app = os.environ.get("HEARTHGUARD_BACKEND_FLY_APP", "hearthguard-backend").strip()
        return f"http://{backend_app}.internal:8080"
    return "http://localhost:8080"


async def verify_vision_token_cipher(db: DatabaseManager, cipher: TokenCipher) -> str | None:
    """Verify `cipher` can decrypt active `RingAccountRow` tokens; returns safe error detail or None."""
    async with db.session() as session:
        rows = list(
            (
                await session.execute(
                    select(RingAccountRow)
                    .where(RingAccountRow.auth_status == "ACTIVE")
                    .order_by(RingAccountRow.updated_at_ms.desc())
                    .limit(5)
                )
            ).scalars()
        )
    for row in rows:
        try:
            cipher.decrypt(row.access_token_enc, kid=row.token_kid, aad=row.ring_account_id)
        except TokenCryptoError as exc:
            return f"token_kid={row.token_kid} ({exc})"
    return None


async def _record_vision_standby_heartbeat(
    db: DatabaseManager,
    *,
    model_name: str,
    status_code: str,
    note: str,
) -> None:
    """Mark vision worker in standby (`last_heartbeat_ms=0`, `token_cipher_ok=False`) so backend fallback handles jobs."""
    details = {
        "status": status_code,
        "model_name": model_name,
        "token_cipher_ok": False,
        "note": note,
    }
    try:
        async with db.session() as session, session.begin():
            row = await session.get(DeadManHeartbeatRow, "hearthguard-vision")
            if row is None:
                session.add(
                    DeadManHeartbeatRow(
                        service_name="hearthguard-vision",
                        last_heartbeat_ms=0,
                        external_ping_ok=False,
                        details_json=json.dumps(details),
                    )
                )
            else:
                row.last_heartbeat_ms = 0
                row.external_ping_ok = False
                row.details_json = json.dumps(details)
    except Exception as exc:
        logger.warning("vision_standby_heartbeat_write_failed", error=str(exc))


async def _async_daemon_main() -> None:
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_event.set)

    engine = load_pose_engine_from_env()
    model_name = str(getattr(engine, "_model_name", getattr(engine, "model_name", "onnx")))
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        logger.warning(
            "vision_worker_awaiting_database_url",
            model_name=model_name,
            note="Set DATABASE_URL secret on hearthguard-vision to consume Postgres vision_jobs directly.",
        )
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=60.0)
            except TimeoutError:
                logger.info("vision_worker_standby_heartbeat", status="awaiting_database_url")
        return

    db = DatabaseManager(database_url, pool_size=2, max_overflow=2, pool_timeout=2.0)
    if not os.environ.get("HEARTHGUARD_TOKEN_ENCRYPTION_KEYS", "").strip():
        note = (
            "Set HEARTHGUARD_TOKEN_ENCRYPTION_KEYS on hearthguard-vision matching "
            "hearthguard-backend so vision can decrypt Ring OAuth tokens. "
            "Standing by so backend embedded fallback can process Ring jobs."
        )
        logger.error(
            "vision_worker_awaiting_token_encryption_key", model_name=model_name, note=note
        )
        await _record_vision_standby_heartbeat(
            db,
            model_name=model_name,
            status_code="awaiting_token_encryption_key",
            note=note,
        )
        try:
            while not stop_event.is_set():
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=60.0)
                except TimeoutError:
                    logger.warning(
                        "vision_worker_standby_heartbeat",
                        status="awaiting_token_encryption_key",
                    )
        finally:
            await db.dispose()
        return

    cipher = TokenCipher.from_env()
    while not stop_event.is_set():
        try:
            mismatch = await verify_vision_token_cipher(db, cipher)
        except Exception as exc:
            logger.warning("vision_token_cipher_check_error", error=str(exc))
            mismatch = None
        if mismatch is None:
            break
        note = (
            f"HEARTHGUARD_TOKEN_ENCRYPTION_KEYS on hearthguard-vision cannot decrypt active Ring "
            f"tokens ({mismatch}). Set the exact same key as hearthguard-backend. "
            "Standing by so backend embedded fallback can process Ring jobs."
        )
        logger.error(
            "vision_worker_token_key_mismatch",
            model_name=model_name,
            configured_primary_kid=cipher.primary_kid,
            detail=mismatch,
            note=note,
        )
        await _record_vision_standby_heartbeat(
            db,
            model_name=model_name,
            status_code="token_key_mismatch",
            note=note,
        )
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=60.0)
        except TimeoutError:
            continue

    if stop_event.is_set():
        await db.dispose()
        return

    scopes_raw = os.environ.get("RING_OAUTH_SCOPES", "").strip()
    auth_config = RingAuthConfig(
        client_id=os.environ.get("RING_CLIENT_ID", "unconfigured_client_id"),
        client_secret=os.environ.get("RING_CLIENT_SECRET", "unconfigured_client_secret"),
        redirect_uri=os.environ.get(
            "RING_REDIRECT_URI", "http://localhost:8080/auth/ring/callback"
        ),
        scopes=[s for s in scopes_raw.split() if s],
    )
    rtsps_strategy_raw = os.environ.get("RING_RTSPS_AUTH_STRATEGY", "bearer_header").strip().lower()
    rtsps_strategy = (
        RtspsAuthStrategy(rtsps_strategy_raw)
        if rtsps_strategy_raw in {s.value for s in RtspsAuthStrategy}
        else RtspsAuthStrategy.BEARER_HEADER
    )
    ring_client = RingPartnerClient(rtsps_auth_strategy=rtsps_strategy)
    backend_url = _resolve_backend_url_from_env()
    enable_debug = os.environ.get("HEARTHGUARD_ENABLE_DEBUG_UI", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    raw_hist_env = os.environ.get("HEARTHGUARD_ENABLE_HISTORY_POLLER", "true").strip().lower()
    enable_hist = raw_hist_env not in {"0", "false", "no", "off"}

    runtime = MultiHomeVisionRuntime(
        db=db,
        engine=engine,
        ring_client=ring_client,
        cipher=cipher,
        auth_config=auth_config,
        backend_base_url=backend_url,
        enable_debug_overlay=enable_debug,
    )
    logger.info(
        "hearthguard_vision_runtime_started",
        model_name=runtime.model_name,
        backend_url=backend_url,
        history_poller=enable_hist,
    )
    try:
        await runtime.run_forever(
            stop_event=stop_event,
            enable_history_poller=enable_hist,
        )
    finally:
        await runtime.aclose()
        await ring_client.aclose()
        await db.dispose()
        logger.info("hearthguard_vision_runtime_stopped")


def run_daemon_from_env() -> None:
    """Entrypoint invoked by `python -m hearthguard_vision.pipeline` in Docker/Fly.io."""
    asyncio.run(_async_daemon_main())
