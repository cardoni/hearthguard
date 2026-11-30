# Ring Appstore Certify & Production Launch Preflight Checklist

Use this checklist alongside the live automated preflight endpoint (`GET /v1/admin/certify-preflight`) and [RING_UNKNOWNS.md](./RING_UNKNOWNS.md) before submitting HearthGuard to Ring Appstore Certification.

---

## 1. Automated Preflight Checks (`GET /v1/admin/certify-preflight`)

Run against staging before submission and confirm `"overall_ready": true` (`blocker_count: 0`):

| Check ID | Severity | Requirement |
|---|---|---|
| `fail_closed_api_auth` | BLOCKER | `HEARTHGUARD_INTERNAL_API_KEY` and `HEARTHGUARD_ADMIN_API_KEY` set (constant-time `Depends` verification). |
| `token_encryption_keyring` | BLOCKER | `HEARTHGUARD_TOKEN_ENCRYPTION_KEYS` persistent AES-256-GCM keyring configured with primary `kid`. |
| `webhook_hmac_secret` | BLOCKER | `RING_WEBHOOK_HMAC_SECRET` set; raw-byte HMAC `X-Signature: sha256=...` enforced. |
| `debug_ui_disabled` | BLOCKER | `HEARTHGUARD_ENABLE_DEBUG_UI=false` (`/debug/*` returns `404`). |
| `video_only_zero_audio_scopes` | BLOCKER | `RING_OAUTH_SCOPES` contains zero audio/mic/two-way-talk scopes (CA Penal Code § 632). |
| `vlm_egress_disabled_by_default` | BLOCKER | `DetectionThresholds.vlm_enabled == False` until Ring Partner Agreement explicitly allows VLM egress. |
| `postgres_backing_store` | BLOCKER | Managed/Unmanaged Postgres active with Alembic `0001..0004` applied (`pg_advisory_xact_lock` + `FOR UPDATE SKIP LOCKED`). |
| `ring_portal_credentials_and_scopes` | BLOCKER | Real `RING_CLIENT_ID`, `RING_CLIENT_SECRET`, HTTPS `RING_REDIRECT_URI`, and Portal-verified `RING_OAUTH_SCOPES`. |
| `external_deadman_watchdog` | WARNING | `DEADMAN_WATCHDOG_URL` (Healthchecks.io / Better Stack) configured for external liveness monitoring. |

---

## 2. Ring Partner API Empirical Staging Verification

Once Ring Developer Portal Early Access credentials are provisioned, run:

```bash
uv run python scripts/probe_ring_staging.py --help
```

Confirm and document every item in [RING_UNKNOWNS.md](./RING_UNKNOWNS.md):

- [ ] **OAuth Scope Minimization:** Verify exact certified scopes on Ring Portal Certify page (scopes cannot be removed after certification without Ring Support). Confirm zero audio scopes.
- [ ] **Dual-Mode Linking & Billing Decision (ADR-004):** Confirm whether Ring Appstore billing (`RingInitiatedLinkingStrategy` + `RingAppstoreBillingGate`) or Partner-initiated PKCE (`PartnerInitiatedPkceStrategy` + `StandaloneBillingGate` flat `$14.99/home/mo`) applies to the target SKU.
- [ ] **48-Hour Rotating Refresh Token Soak:** Verify zero `invalid_grant` races under concurrent worker load and immediate `NEEDS_REAUTH` family alert on simulated token revocation.
- [ ] **Webhook Push vs. Staging Poll Fallback:** Confirm `motion_detected` webhook latency (`p95 <= 60s` end-to-end budget) and `request_id` dedupe across duplicate deliveries.
- [ ] **Wired vs. Battery Camera Behavior:** Verify `image/download` freshness on idle cameras, wired RTSPS micro-probe fallback, and battery onboarding warnings (never wake battery cams every 30s).
- [ ] **Video-Only Enforcement Proof:** Verify PyAV `allowed_media_types="video"` and WHEP SDP audio-line rejection against live Ring media streams.
- [ ] **Partner Agreement Legal Review:** Confirm 30-day face-blurred incident frame retention policy and whether external VLM verification is permitted before ever toggling `vlm_enabled=True`.

---

## 3. CV Model Licensing & Evaluation Ship Gates

- [ ] Run `uv run python scripts/fetch_models.py --out-dir models --verify` — confirm strictly Apache-2.0 / CC-BY-4.0 MS COCO checkpoints (`RTMDet-tiny` + `RTMPose-s`), zero AGPL Ultralytics, zero `aic`/`halpe`/`crowdpose`/`mpii`/`body8`/`obj365`.
- [ ] Run `make ci` (`ruff`, `mypy --strict`, `pytest`, `make eval`) — confirm all 5 § 8 ship gates PASS:
  - Fall Recall `>= 90%`
  - Long-Lie Recall `>= 98%`
  - End-to-End Alert Latency `p95 <= 60s`
  - False-Positive Rate `<= 0.15 / home / week`
  - Estimated Monthly COGS `<= $2.50 / home / mo`
- [ ] Benchmark real exported ONNX `RTMDet-tiny` + `RTMPose-s` weights on daylight & monochrome night-IR clips via `uv run python scripts/fetch_models.py --benchmark --models-dir models`.

---

## 4. Accessibility, Privacy & Legal Launch Readiness

- [ ] Counsel review completed for [PRIVACY_POLICY_TEMPLATE.md](./PRIVACY_POLICY_TEMPLATE.md) and [TERMS_AND_CONSENT_TEMPLATES.md](./TERMS_AND_CONSENT_TEMPLATES.md).
- [ ] Resident Consent (`resident_monitoring`) and Caregiver Notice (`caregiver_notice`) flow verified in `/legal` PWA and persisted via `POST /v1/homes/{home_id}/consent`.
- [ ] WCAG 2.2 AA check passed across `/`, `/ack/[token]`, `/dashboard`, `/setup/zones`, and `/legal` (skip link, `>= 44px` targets, visible focus rings, keyboard-only zone creation, high contrast dark theme).
- [ ] Multi-tenant isolation verified: `family_admin`/`family_viewer` tokens cannot read or mutate other homes (`403 Forbidden`), and `GET /ack/{token}` never mutates state.
