# ADR-002: COCO-Only ONNX RTMDet-tiny + RTMPose-s + dt-Aware ByteTrack

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

We require multi-person 2D pose estimation (caregiver + resident concurrently in frame) that runs CPU-only within a `<$3/home/month` compute budget, detects crumpled/horizontal/axial floor postures reliably, rejects pets and static TVs, and uses strictly permissive commercial-safe licenses (no unlicensed AGPL-3.0 Ultralytics YOLO).

## Decision

1. **Two-stage ONNX pipeline (`CPUExecutionProvider`):**
   - Stage 1: **COCO 80-class `RTMDet-tiny`** (Apache-2.0 code, CC-BY-4.0 COCO dataset). Detects `person` plus `cat`, `dog`, `bed`, `couch`, `chair`, and `tv` in a single ~12ms CPU pass—enabling automatic pet rejection and setup furniture-zone suggestions.
   - Stage 2: **COCO-only `RTMPose-s`** (17 keypoints, 256x192 SimCC, Apache-2.0 code, CC-BY-4.0 COCO dataset). Explicitly reject checkpoints trained on mixed non-commercial academic datasets (CrowdPose/MPII/Halpe/AI Challenger).
2. **Quantization gate:** Default to FP32; only ship INT8 after Phase 0/1 benchmarking verifies zero recall regression on IR night-mode and occluded floor postures.
3. **Tracking & ID-flicker immunity:** Use a `dt`-aware **ByteTrack** (MIT-style IoU + constant-velocity Kalman tracker) paired with **SpatialFloorCluster** persistence so track-ID splits during 5 fps streaming or `WATCH` snapshots never reset `DOWN_STATE` timers.
4. **Optional VLM second opinion:** Strictly behind `vlm_enabled=False` default, per-home monthly cap, and mandatory pre-flight face blurring using a 3-frame temporal filmstrip.

## Consequences

- Same ONNX graph runs on Fly.io x86/ARM CPUs today, Apple Silicon locally, and future edge hardware NPUs (Hailo, RK3588, Jetson, Qualcomm) tomorrow.
- Full license compliance documented in `docs/MODEL_LICENSES.md`.
