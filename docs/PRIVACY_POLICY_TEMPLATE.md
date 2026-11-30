# HearthGuard Privacy Policy Template

> **Template Notice:** This document is an engineering-aligned privacy policy template reflecting HearthGuard's exact technical architecture and hard privacy guardrails. Have qualified legal counsel review and localize it before commercial launch.

**Policy Version:** `2026-11-v1`

---

## 1. Core Privacy Commitments

HearthGuard is designed from the ground up for dignified, minimal-footprint senior safety monitoring:

1. **Strictly Video-Only — Zero Audio Capture:** HearthGuard requests zero microphone, audio, or two-way talk permissions from connected camera providers. Media ingestion enforces video-only decoding at both the stream transport layer (`allowed_media_types="video"` in FFmpeg/PyAV) and WebRTC SDP negotiation (`m=audio` rejected). This design aligns with two-party consent audio statutes, including California Penal Code § 632.
2. **Zero Facial Recognition or Biometric Identifiers:** HearthGuard performs anonymous human bounding-box and 17-point COCO body-pose estimation only. It **never** extracts facial embeddings, voiceprints, gait signatures, or biometric identifiers as defined under CCPA/CPRA, Illinois BIPA, Texas CUBI, or Washington biometric privacy laws.
3. **Automatic Face-Blur Before Storage:** Before any incident verification still frame is saved to the database or displayed in an alert link, detected head/face regions are irreversibly blurred in memory. Raw unblurred video frames are processed ephemerally in RAM and discarded immediately.
4. **No Continuous Cloud Video Recording:** HearthGuard does not create a secondary 24/7 cloud archive of home video. Cameras remain idle until a motion event or safety timer triggers short, bounded inference.
5. **No Caregiver Behavioral Scoring:** Caregiver visit logs record only non-biometric household occupancy counts and entry/exit timestamps (arrival time, departure time, and visit duration).

---

## 2. Information We Collect & Process

| Data Category | Purpose | Retention Default |
|---|---|---|
| **Ring Account ID & Encrypted OAuth Tokens** | Maintain authorized connection to user-selected cameras. Keyed strictly by stable Ring Account ID (never email/name). Encrypted with AES-256-GCM. | Deleted immediately upon disconnect/revocation. |
| **Camera Metadata & User-Drawn Zone Polygons** | Room labels, power source (`wired`/`battery`), online status, and normalized `[0, 1]` polygons (`bed`, `couch_chair`, doorways). | Retained while home is active; deleted on account deletion. |
| **Anonymous Safety Telemetry** | Pose state transitions (`UPRIGHT`, `DOWN_STATE`, `STOOD_BACK_UP`), home occupancy state (`HOME_OCCUPIED`, `AWAY`, `VISIT_ACTIVE`), and non-biometric caregiver visit arrival/departure timestamps. | 90 days (configurable per home). |
| **Face-Blurred Incident Verification Frames** | 1–3 blurred still JPEG frames attached to an active fall/long-lie alert so designated family contacts can verify whether help is needed. | **30 days maximum**, purged automatically on TTL expiry (or earlier upon user request). |
| **Escalation Contact Information** | Display name, phone number (SMS/voice), email, and push subscription for family contacts designated by the account holder. | Retained while contact is configured; deleted on removal. |
| **Media Access Audit Logs** | Timestamp, actor label, and channel whenever an incident verification frame is viewed or acknowledged. | 180 days for household security auditing. |

---

## 3. External AI / VLM Processing Policy

- By default, **external VLM second-opinion verification is disabled (`vlm_enabled=False`)**.
- No camera frames are transmitted to third-party AI APIs unless explicitly enabled after confirming compliance with applicable camera partner agreements and notifying the household. Even if enabled in the future, only face-blurred, zero-retention API payloads may be used.

---

## 4. Security Controls

- **Encryption in Transit & At Rest:** TLS 1.3 / HTTPS for all API, webhook, and media transports; AES-256-GCM envelope encryption with key-ID (`kid`) rotation for stored OAuth tokens.
- **Multi-Tenant Isolation:** Scoped per-home and per-organization access tokens are hashed (SHA-256) at rest and verified with strict home-boundary authorization on every request.
- **POST-Only Alert Links:** Signed incident verification links never mutate state on HTTP `GET` so messaging-app link previews cannot accidentally dismiss an active fall alert.

---

## 5. Resident & Household Rights (CCPA/CPRA & General Privacy)

Authorized account holders and monitored residents may at any time:

- **Pause Monitoring:** Toggle "Away / Pause Monitoring" in the dashboard or disconnect camera access directly inside the Ring app.
- **Audit Media Views:** Inspect the Media Access Audit Log for any incident.
- **Request Export or Deletion:** Request immediate purge of blurred incident frames, visit logs, telemetry, and linked camera tokens. Disconnecting the integration revokes tokens and halts all stream ingestion immediately.
