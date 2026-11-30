# ADR-003: RTSPS via PyAV Primary, WHEP via aiortc Fallback (Video-Only)

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

The Ring Partner API exposes live streams via both WebRTC/WHEP (`POST /v1/devices/{id}/media/streaming/whep/sessions`) and RTSPS (`rtsps://video.rtsp.amazonvision.com:322/v1/devices/{id}/stream`). Long-lived streams run in stateful containers and directly drive unit economics (`<$3/home/month`). Under California Penal Code §632, the system must never capture, decode, or persist audio.

## Decision

1. Use **RTSPS via `PyAV`** (FFmpeg C bindings) as the primary live transport inside `CameraSource.open_stream()`, keeping **WHEP via `aiortc`** as a feature-flagged fallback (`transport_mode=whep`).
2. Decimate frames at the C decoder layer (`skip_frame="NONREF"` during `ACTIVE`, `skip_frame="NONKEY"` for IDR-only `WATCH` probes) to cut CPU cost >50% vs. pure-Python `aiortc` DTLS/SRTP/ICE.
3. Run PyAV network I/O on isolated worker threads with strict FFmpeg socket timeouts (`stimeout` / `rw_timeout`) so a half-open socket can never stall the asyncio event loop.
4. **Hard Video-Only Enforcement:** Never open audio streams in PyAV (`stream.type == "video"` only), reject audio media lines in WHEP SDP offers, and enforce an automated test asserting `VideoOnlyViolationError` / zero audio packet decoding.
5. Make `WATCH` polling **power- and capability-aware** (fresh `image/download` if verified in Phase 1; else low-rate IDR-only stream or micro-probe on wired cameras; reduced cadence + onboarding warning on battery cameras).

## Consequences

- Lower CPU/RAM per stream and better reconnect stability on Fly.io containers.
- RTSPS authentication details remain isolated behind `RtspsAuthStrategy` with `TODO(verify)` until probed in Phase 1.
