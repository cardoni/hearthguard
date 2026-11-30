# Computer Vision Model & Dataset License Ledger

Commercial-use compliance ledger for HearthGuard. **Zero AGPL-3.0 code or non-commercial training dataset weights are permitted in production artifacts.**

## Production Inference Models (Approved)

| Component | Model | Framework / Code License | Training Dataset & License | Status | Notes |
|---|---|---|---|---|---|
| Stage 1 Object Detector | `RTMDet-tiny` (COCO 80-class, 640x640 or 416x416 ONNX) | MMDetection — **Apache-2.0** | MS COCO 2017 — **CC-BY-4.0** (annotations) / Flickr terms | Approved | Outputs `person`, `cat`, `dog`, `bed`, `couch`, `chair`, `tv` in one pass. |
| Stage 2 2D Pose Estimator | `RTMPose-s` (COCO-only, 17 keypoints, 256x192 SimCC ONNX) | MMPose — **Apache-2.0** | MS COCO 2017 — **CC-BY-4.0** | Approved | **MUST be COCO-only checkpoint (`rtmpose-s_8xb256-420e_coco-256x192`).** Reject any Body8 / Halpe / CrowdPose / MPII / AI Challenger checkpoints due to non-commercial dataset restrictions. |
| Multi-Object Tracker | `dt`-aware ByteTrack (in-repo implementation) | HearthGuard / ByteTrack algorithm — **MIT** | N/A (algorithmic) | Approved | Clean in-repo NumPy/Kalman implementation; no GPL dependencies. |
| Inference Runtime | `onnxruntime` | **MIT** | N/A | Approved | CPUExecutionProvider (x86_64 / arm64); portable to edge NPUs. |
| Video Demuxer | `PyAV` (`av`) | **BSD-3-Clause** (bundled FFmpeg LGPL build; verify codec flags before commercial binary distribution) | N/A | Approved (verify FFmpeg build flags before Phase 4) | Strictly video-only decode; audio tracks ignored/rejected. |

## Explicitly Disallowed in Production

- **Ultralytics YOLO (`ultralytics` package / YOLOv8/v11 weights):** AGPL-3.0 without commercial enterprise license.
- **MMPose `body8` / `halpe` / `aic` / `mpii` mixed-dataset checkpoints:** Non-commercial academic dataset clauses.

## Offline Evaluation Datasets (Local Benchmarking Only — Never Shipped)

| Dataset | Use Allowed | Commercial Bundling | Notes |
|---|---|---|---|
| **UR Fall Detection (URFD)** | Local offline algorithm evaluation only | **PROHIBITED** | Verify University of Rzeszów academic license before download; never train production weights or ship clips. |
| **Le2i / ImViA Fall Dataset** | Local offline algorithm evaluation only | **PROHIBITED** | Academic benchmarking only; short clips extended via synthetic long-lie harness. |
| **HearthGuard Synthetic Scenarios** | CI, unit tests, `make eval` baseline | Permitted (generated in-repo) | Deterministic procedural pose & MP4 scenarios in `eval/synthetic_scenarios.py`. |
| **Owner-Recorded Staged Clips** | Private local/encrypted evaluation only | Never committed to git | Consent-recorded clips from uncle's apartment (gitignored under `eval/datasets/private/`). |
