# Security & Public-Repository Policy

HearthGuard is developed in the open. Because this platform monitors vulnerable seniors in private residences, security and privacy are non-negotiable invariants:

## Hard Repository Invariants
- **Zero secrets in git:** Never commit `.env` files, Ring OAuth credentials, HMAC secrets, Fly.io/Twilio/VLM tokens, encryption keys, database URLs, or personal contact details. Production and staging secrets live strictly in runtime secret stores (e.g., `flyctl secrets set`).
- **Zero private camera media or device identifiers:** Real camera clips, frames, and staging probe logs (`docs/RING_PROBE_RESULTS*.md`, `eval/datasets/private/`) are gitignored and must never be committed.
- **Video-only compliance (CA Penal Code §632):** Audio streams are rejected at both the FFmpeg/PyAV demux layer (`allowed_media_types="video"`) and WebRTC/WHEP SDP layer (`m=audio` rejection).
- **Face blurring by default:** Incident frames and optional VLM crops are face-blurred in memory prior to serialization or egress.
- **No facial recognition or biometrics:** Caregiver visit logs use strictly non-biometric doorway and occupancy signals.

## Reporting a Vulnerability
Please report security vulnerabilities privately via GitHub Security Advisories rather than opening a public issue.
