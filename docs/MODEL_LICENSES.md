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
| **OmniFall Annotations & Splits** (`simplexsigil2/omnifall` @ `83572a37b9e3`) | Local / internal algorithm evaluation only | **PROHIBITED** | **CC BY-NC-SA 4.0**. 16-class temporal annotations and CS/CV/Syn splits. Never train production weights or redistribute clips. |
| **OmniFall OF-Syn** (12k AV1 synthetic videos) | Local / internal algorithm evaluation only | **PROHIBITED** | **CC BY-NC-SA 4.0** (hosted on `simplexsigil2/omnifall`). Demographic & camera-viewpoint stress testing only; never ship or redistribute. |
| **OmniFall OF-Staged — GMDCSA24** (160 videos) | Local / internal algorithm evaluation only | **PROHIBITED** | Repository license **MIT**; human footage is gitignored and never redistributed or trained into production weights. |
| **OmniFall OF-Staged — CAUCAFall / EDF / OCCU** | Local / internal algorithm evaluation only | **PROHIBITED** | **CC BY 4.0** (Mendeley / Zenodo). Local evaluation only; never redistribute raw clips. |
| **OmniFall OF-Staged — Le2i / MCFD / UP-Fall / CMDFall** | Local / internal algorithm evaluation only | **PROHIBITED** | **CC BY-NC-SA 3.0** (Le2i) / academic research-only (MCFD, UP-Fall, gated CMDFall). Obtain from original authors; never redistribute. |
| **OmniFall OF-ItW — OOPS-Fall** (818 wild videos) | Local wild holdout evaluation only | **PROHIBITED** | **CC BY-NC-SA 4.0** (non-commercial research/educational only). Strictly held out — never tune on or redistribute. |
| **UR Fall Detection (URFD)** | Local offline algorithm evaluation only | **PROHIBITED** | Verify University of Rzeszów academic license before download; never train production weights or ship clips. |
| **HearthGuard Synthetic Scenarios & Scenario Matrix** | CI, unit tests, `make eval` baseline | Permitted (generated in-repo) | Deterministic procedural pose & MP4 scenarios in `eval/synthetic_scenarios.py` and `eval/scenario_matrix.py` (prompt/seed catalog in `eval/synthetic_prompts.json`). |
| **Owner-Recorded Staged Clips** | Private local/encrypted evaluation only | Never committed to git | Consent-recorded clips from a test residence (gitignored under `eval/datasets/private/`). |
