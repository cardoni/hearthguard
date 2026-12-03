<p align="left">
  <img src="docs/assets/hearthguard-icon.svg" alt="HearthGuard logo" width="72" height="72" />
</p>

# HearthGuard

**Video-only senior-safety monitoring platform** — starting on the official Ring Partner API and architected for multi-vendor cloud cameras, local LAN cameras (RTSP/ONVIF), and future zero-touch pre-provisioned edge hardware.

## Core Design Principles

- **Catch the "long lie," not just motion clips:** Uses live stream + active room `WATCH` monitoring and two-tier `DOWN_STATE` detection (fast open-floor collapse + sustained/ambiguous floor persistence + blind-spot disappearance tracking).
- **Perspective-safe 2D geometry:** Anchors zone polygons on ankle/ground-contact points (never hips), learns a per-camera 2D perspective scale and radial wide-angle vertical field, and decouples `DOWN_STATE` timers from track-ID flicker via spatial floor clusters.
- **Privacy & legal guardrails:** Video-only (zero audio decode/capture under CA Penal Code §632), zero facial recognition (CCPA/CPRA/BIPA), face-blurred incident-only retention (30-day default), FDA general-wellness framing (never auto-calling 911).
- **Vendor-agnostic & edge-ready (ADR-005):** `FrameSource` -> `VisionPipeline` (Apache-2.0 COCO-only ONNX `RTMDet-tiny` + `RTMPose-s`) -> `TelemetryEvent` API -> `Backend`.

## Cloud-First Workflow (Minimal Local CPU)

- **Cloud CI & Evals:** Push to GitHub to run `ruff`, `mypy --strict`, `pytest`, `make eval`, and Docker container builds on GitHub Actions Linux runners (`.github/workflows/ci.yml`).
- **Cloud Runtime Workers (Fly.io):** Deploy manually using Fly's remote Docker builders (no local Docker builds required), or push to `main` to trigger automatic path-aware deploys via [`.github/workflows/deploy.yml`](.github/workflows/deploy.yml) once `FLY_API_TOKEN` (and optional `NEXT_PUBLIC_APP_URL` / `NEXT_PUBLIC_API_BASE_URL` repo variables) are configured in GitHub Actions:
  ```bash
  make fly-deploy-backend
  make fly-deploy-vision
  make fly-deploy-web NEXT_PUBLIC_APP_URL=https://hearthguard.fly.dev NEXT_PUBLIC_API_BASE_URL=https://<your-backend-host>
  ```

## Platform Admin Reprocessing & Pipeline Versioning

Platform owners can re-classify recent Ring cloud clips and re-summarize platform telemetry from the owner-only `/admin` dashboard whenever vision or backend summarization improvements ship:

1. **Restrict owner access via Fly secrets (never commit real emails):**
   ```bash
   flyctl secrets set HEARTHGUARD_OWNER_ADMIN_EMAILS="owner@example.com" --app hearthguard-backend
   ```
   (If unset, `HEARTHGUARD_OWNER_ADMIN_EMAILS` falls back to `HEARTHGUARD_BOOTSTRAP_ADMIN_EMAILS`. Only verified OIDC sessions matching this allowlist can view `/admin` or call `/v1/admin/reprocess/*`.)

2. **Bump the pipeline version when deploying algorithm tweaks:**
   - Update `VISION_PIPELINE_VERSION` (for ONNX, pose, geometry, tracking, mobility, or fall state-machine changes) and/or `SUMMARY_PIPELINE_VERSION` (for daily digest, visit, or insight changes) in [`packages/core/src/hearthguard_core/versions.py`](packages/core/src/hearthguard_core/versions.py).
   - You can also override versions at runtime via `HEARTHGUARD_VISION_PIPELINE_VERSION`, `HEARTHGUARD_SUMMARY_PIPELINE_VERSION`, or append a commit suffix with `HEARTHGUARD_GIT_SHA`.
   - After deploying, `/admin` automatically highlights stale clips and digests from the past 2 days and lets you launch a **`full_vision`** (Ring cloud clips decoded strictly video-only in memory) or **`resummarize_only`** (fast backend rules/digest refresh) run.

3. **Dry-Run Diff -> Promote safety workflow:**
   - Runs default to **Dry-Run Diff** over today & yesterday so you can inspect per-home before/after metrics, false-alarm suppression rates, and daily summary narrative diffs before clicking **Promote**.
   - Live safety alerts (`priority=0`) always preempt background reprocessing (`priority=100`).
   - Reprocessing is strictly silent (never triggers Twilio SMS/voice alerts or resends nightly digests), preserves human-acknowledged incidents and audit logs, and respects each home's opt-in face-blurred VLM setting.

## Local Quickstart

```bash
make sync            # Installs Python 3.12 + workspace deps via uv
make ci              # Runs lint, strict mypy, pytest, and `make eval`
make eval            # Generates eval/reports/eval_report.md and eval_report.json
make fetch-omnifall  # Optional: fetches pinned OmniFall splits locally (see eval/README.md)
```

See [eval/README.md](eval/README.md) for the OmniFall 16-class taxonomy mapping, per-split license ledger, reproduction guide, baseline vs. tuned metrics, and wild holdout results.

## Architecture Decision Records

- [ADR-001](docs/adr/ADR-001-unified-python-backend.md): Unified Python 3.12 Backend + Postgres Queue
- [ADR-002](docs/adr/ADR-002-onnx-rtmdet-rtmpose-bytetrack.md): COCO-only ONNX `RTMDet-tiny` + `RTMPose-s` + `dt`-aware ByteTrack
- [ADR-003](docs/adr/ADR-003-rtsps-pyav-primary.md): `RTSPS` via `PyAV` Primary, `WHEP` via `aiortc` Fallback (Video-Only)
- [ADR-004](docs/adr/ADR-004-dual-mode-auth-billing.md): Dual-Mode OAuth Linking, Advisory-Locked Token Rotation & Billing Strategy
- [ADR-005](docs/adr/ADR-005-vendor-agnostic-edge-boundary.md): Vendor-Agnostic & Edge-Ready `TelemetryEvent` Boundary

## License

HearthGuard is licensed under the **Functional Source License, Version 1.1, MIT Future License (`FSL-1.1-MIT`)** — see [LICENSE](LICENSE).

- Free to inspect, self-host internally, learn from, and modify for any non-competing purpose.
- Commercial competing products or services are prohibited without a separate commercial license.
- Each released version automatically converts to the standard **MIT License** two years after its release date.
