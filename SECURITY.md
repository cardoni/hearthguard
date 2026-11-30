# Security & Public-Repository Policy

HearthGuard is developed in the open. Because this platform monitors vulnerable seniors in private residences, security and privacy are non-negotiable invariants:

## Hard Repository Invariants
- **Zero secrets in git:** Never commit `.env` files, Ring OAuth credentials, HMAC secrets, API keys, Fly.io/Twilio/VLM tokens, encryption keys, database URLs, or personal contact details. Production and staging secrets live strictly in runtime secret stores (e.g., `flyctl secrets set`).
- **Zero private camera media or device identifiers:** Real camera clips, frames, and staging probe logs (`docs/RING_PROBE_RESULTS*.md`, `eval/datasets/private/`) are gitignored and must never be committed.
- **Video-only compliance (CA Penal Code §632):** Audio streams are rejected at both the FFmpeg/PyAV demux layer (`allowed_media_types="video"`) and WebRTC/WHEP SDP layer (`m=audio` rejection).
- **Face blurring by default:** Incident frames and optional VLM crops are face-blurred in memory prior to serialization or egress.
- **No facial recognition or biometrics:** Caregiver visit logs use strictly non-biometric doorway and occupancy signals.

## Fail-Closed HTTP Authentication Policy
- **Ring webhooks (`POST /webhooks/ring`):** Verified in constant time via raw-body HMAC-SHA256 (`RING_WEBHOOK_HMAC_SECRET`). Returns `503` if unconfigured and `401` on invalid signatures.
- **Internal worker APIs (`POST /v1/telemetry`, `POST /debug/frame/{camera_id}`):** Protected by constant-time Bearer token verification (`HEARTHGUARD_INTERNAL_API_KEY`). Fail-closed (`503` if unconfigured, `401` if missing or invalid).
- **Operator/admin APIs (`GET /auth/ring/start`, `GET /v1/homes/{id}/cameras`, `POST /v1/ring/accounts/{id}/sync-devices`):** Protected by constant-time Bearer or HTTP Basic auth (`HEARTHGUARD_ADMIN_API_KEY`). Fail-closed (`503` if unconfigured, `401` if missing or invalid). OAuth `state` values are single-use and expire automatically after 10 minutes.
- **Live debug pose overlay (`/debug/*`):** Disabled by default (`HEARTHGUARD_ENABLE_DEBUG_UI=false`, returning `404` on all `/debug/*` routes). When explicitly enabled for staging verification, read endpoints require admin auth (Bearer or browser Basic auth) with `Cache-Control: no-store`, frame publishing requires internal worker auth, and the inspector HTML renders metadata exclusively via safe DOM `textContent` APIs (no `innerHTML`).

## Reporting a Vulnerability
Please report security vulnerabilities privately via GitHub Security Advisories rather than opening a public issue.
