# ADR-005: Vendor-Agnostic & Edge-Ready TelemetryEvent Boundary

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

HearthGuard starts on Ring cameras via the official Ring Partner API, but our long-term roadmap includes other cloud camera vendors, local LAN cameras (RTSP/ONVIF via a home bridge), bespoke zero-touch pre-provisioned edge cameras (on-device ONNX inference + optional eSIM cellular fallback + future 60GHz mmWave bathroom radar), and scaling from direct-to-family to municipal/enterprise deployments.

## Decision

Enforce a clean three-stage boundary from Phase 0:

1. **`FrameSource` adapter:** Abstracts *where frames and motion triggers come from* (`ReplayFileFrameSource`, `RingPartnerCameraSource`, personal `RingDevCameraSource`, future `LanRtspFrameSource`, or `EdgeLocalSensorSource`).
2. **`VisionPipeline` runtime:** Pure, stateless-config ONNX + tracking + geometry + per-camera state machine that consumes `FramePacket`s and emits typed **`TelemetryEvent`** messages (`person_state`, `zone_transition`, `fall_suspected`, `incident_triggered`, `near_miss`, `stood_back_up`, `blind_spot_disappearance`, `heartbeat`).
3. **`Backend` control plane:** Consumes `TelemetryEvent`s over Postgres queue or authenticated HTTP/mTLS (`POST /v1/telemetry`), driving home occupancy, escalation ladders, caregiver logs, and nightly digests.

Include `org_id`, `camera_provider`, and `power_source` fields in core schemas from day one. Keep MVP strictly general-wellness / family-in-the-loop (never auto-dialing 911); reserve licensed 24/7 UL-listed / TMA Five Diamond central station integration (e.g., Noonlight / RapidSOS) for a future Pro/Municipal tier.

## Consequences

- Zero extra MVP latency or complexity today.
- Running the exact same `VisionPipeline` on a local LAN bridge or bespoke edge camera later requires **zero changes** to escalation, digests, occupancy logic, or the web dashboard, while keeping raw video inside the home and cutting cloud compute to `<$0.15/home/month`.
