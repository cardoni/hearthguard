# HearthGuard Product Roadmap & Competitive Strategy

HearthGuard is a **video-only, zero-biometric senior-safety and daily-reassurance platform** built to help older adults age in place with dignity while giving families calm, actionable peace of mind.

This roadmap benchmarks HearthGuard against commercial Ring App Store elder-care competitors (most notably **Remy**, as well as Beside Care and Density Routines) and documents both **feature parity** and **structural differentiators** — always within HearthGuard's hard privacy, legal, and permissive-licensing guardrails.

---

## Core Non-Negotiable Guardrails

1. **Video-Only (CA Penal Code §632):** Audio is rejected at the FFmpeg/PyAV demuxer (`allowed_media_types="video"`) and WebRTC/WHEP SDP (`m=audio` forbidden).
2. **Zero Facial Recognition or Biometrics (CCPA/CPRA/BIPA):** Anonymous 17-point COCO pose skeletons only. Caregiver visit logs use strictly non-biometric doorway & occupancy counts.
3. **Face-Blurred Before Persistence or Egress:** Every stored incident frame and ephemeral preview blurs detected heads in memory first; incident media expires automatically after 30 days by default.
4. **Permissive CV Licensing Only:** Apache-2.0 / MIT / CC-BY-4.0 COCO-only checkpoints (`RTMDet-tiny` + `RTMPose-s` + in-repo `dt`-aware ByteTrack).
5. **FDA General-Wellness Positioning:** HearthGuard is a reassurance and safety-awareness tool, not a medical device, and **never calls 911 automatically**.
6. **POST-Only Signed Alert Links:** Opening an SMS alert link previews face-blurred frames without mutating incident state.

---

## Competitive Position vs. Remy

| Capability | Remy | HearthGuard Advantage |
| :--- | :--- | :--- |
| **Fall & Long-Lie Detection** | Motion-clip analysis; phone/push/SMS/email alerts | Live-stream `WATCH` polling + two-tier `DOWN_STATE` + spatial floor clusters + blind-spot disappearance catches motionless long lies after clips end |
| **Pricing Economics** | `$19/mo` **per camera** (`$76/mo` for 4 cameras) | `<$3/home/mo` CPU ONNX COGS enables **flat whole-home pricing** (`$14.99/mo` up to 8 cameras) |
| **Privacy & Biometrics** | Face blur + optional facial recognition templates | **Zero audio + zero facial recognition by design** — no biometric templates ever created or stored |
| **Emergency Response** | Family notification | Sequential **contact escalation ladder** + Twilio DTMF voice ack + POST-only signed SMS links + one-tap Call Resident / Call 911 |
| **Ask the App (Q&A)** | Cloud VLM over recorded clips | **Zero-egress grounded Q&A** over structured telemetry, visits, nights, digests & alerts immediately; optional opt-in face-blurred VLM visual scene Q&A in Phase 2 |
| **Changes Over Time** | Multi-week trends + 8-week Doctor's-Visit Summary | Multi-week routine, night, and activity trends + printable 8-week Doctor's-Visit Summary (Pass 1) + CPU pose-derived gait & sit-to-stand metrics (Pass 2) |
| **Hardware Ecosystem** | Ring App Store + proprietary B2B RPM cameras | Vendor-agnostic `TelemetryEvent` boundary (ADR-005): Ring today, LAN RTSP/ONVIF and pre-provisioned local edge hardware next |

---

## Phased Roadmap

### Phase 1 — Commercial-Grade UI Overhaul & High-Impact Family Features (Completed)

- **Warm Hearth Daylight Design System:** Editorial warmth (`Fraunces` + `Plus Jakarta Sans`, warm linen/ivory/terracotta/sage palette matching HearthGuard's brand mark, optional Calm Night Mode, WCAG 2.2 AA+ contrast, 48px+ touch targets, mobile bottom navigation).
- **Commercial Public Website:** Flagship landing page (`/`), interactive "5 Ring motion pings vs. 1 HearthGuard story" comparison, interactive Ask HearthGuard & Daily Story previews, `/features`, `/privacy`, `/pricing` (with interactive whole-home savings calculator), and `/providers` (RPM/RTM & Home-Care Agency showcase).
- **Serene Family Workspace (`/dashboard` Today View):** Reassurance-first hero status, one-tap **Away / With Me**, **Today's Warm Narrative Summary** (at family-chosen local hour + earlier-days history), **Last Night's Story** card, **Today's Chronological Story** timeline, clean room preview cards, and recent caregiver visits.
- **Ask HearthGuard (`/ask` + `POST /v1/homes/{home_id}/ask`):** Natural-language Q&A over structured home data with cited timeline moments, face-blurred visual snapshots when available, and explicit honesty about camera blind spots (zero external video egress).
- **Night Awareness Extensions:** Quiet overnight trips wait for the morning summary; immediate alerts fire for **unexpected nighttime entry-door activity** (`night_entry_door`) and **unusual overnight restlessness** (`night_restlessness`, configurable threshold default 4+ trips), alongside existing `night_out_of_bed` and `bathroom_dwell`.
- **Changes Over Time & 8-Week Doctor's-Visit Summary (`/trends` + `GET /v1/homes/{home_id}/trends`):** 7-day, 28-day, and 8-week plain-language observations, interactive SVG charts (morning start drift, overnight wake-ups, daytime activity), and a print/PDF-ready **Doctor's-Visit Summary** sheet.
- **Alerts That Matter (`GET/PUT /v1/homes/{home_id}/preferences` + `/care`):** Per-category alert toggles, morning deadline, waking quiet hours, night window, restlessness threshold, bathroom dwell threshold, and customizable daily summary delivery hour.
- **Clean Separation of System Diagnostics (`/ingestion`):** Live WebRTC WHEP, Ring OAuth/sync, synthetic drills, Postgres queue, ADR-005 telemetry, and monthly COGS cleanly organized for operators/admins without cluttering the family experience.

### Phase 2 — Proactive Pre-Fall & Passive Mobility Intelligence (Completed — Core Engine, API & UI)

- **CPU Pose-Derived Mobility Wellness Metrics (`apps/vision/src/hearthguard_vision/mobility.py`):**
  - Ground-plane calibrated walking speed proxy (m/s) & cadence proxy (steps/min)
  - Sit-to-stand transition counts and chair-rise duration (seconds)
  - Active minutes vs. sedentary time per day
  - Leaning / furniture-support instability proxy ("reaching or leaning for support")
  - Emits `MOBILITY_SNAPSHOT` ADR-005 telemetry events with zero extra neural-network inference and zero biometrics
- **Trends, Ask & B2B RPM Mobility Integration:**
  - Walking speed SVG chart, chair-rise & support-leaning KPIs in `/trends` and the printable 8-Week Doctor's-Visit Summary
  - Mobility & trip-hazard Q&A intents in **Ask HearthGuard**
  - Structured `GET /v1/rpm/homes/{home_id}/mobility` API endpoint for RPM/RTM care platforms
- **Optional Opt-In Face-Blurred Scene Hazard Architecture (`apps/vision/src/hearthguard_vision/inference/scene_vlm.py`):**
  - `BudgetedSceneHazardAnalyzer` enforcing explicit opt-in kill-switches (`vlm_enabled=False`, `scene_hazards_enabled=False` default until `docs/RING_UNKNOWNS.md` #9 Ring Partner Agreement verification) and monthly per-home budget caps
  - Backend `HAZARD_DETECTED` ingestion firing deduped `trip_hazard` and `kitchen_safety` alerts

### Core Video Pipeline Reliability & Alert Playback (Completed)

- **End-to-End Ring Clip Acquisition & Video-Only Decoding (`packages/ring_client`, `apps/vision`):**
  - 3-tier video acquisition chain: bounded video-only live RTSPS burst -> Ring recorded clip download (`POST /v1/devices/{id}/media/video/download`) decoded strictly video-only (`allowed_media_types="video"`, CA Penal Code §632) -> power-aware snapshot fallback.
  - Expanded Ring webhook ingestion (`motion_detected`, `motion`, `person_detected`, `ding`, `recording_available`, `video_available`, `clip_ready`) plus default-on `HistoryEventPoller` and manual `POST /v1/homes/{home_id}/cameras/scan-clips` trigger.
  - Monotonic timestamp normalization for recorded clips so delayed Ring clips are always analyzed by `VisionPipeline` without skipping fall detection.
- **Durable Analyzed Video Chunk Ledger (`analyzed_media_chunks`, Alembic `0007`):**
  - Every incoming Ring clip, RTSPS burst, snapshot, and live WebRTC capture is deduplicated via `external_chunk_key` and durably marked `ANALYZED` (with frames analyzed, person counts, average inference latency, final state, incident flag, and plain-English detection summary).
  - Exposed via `GET /v1/homes/{home_id}/analyzed-chunks` and surfaced live in System Diagnostics (`/ingestion`).
- **Multi-Frame Alert Capture & Animated Replay (`AlertFramePlayer`):**
  - In-memory per-camera pre-event ring buffer captures face-blurred frames *before* a fall plus descent, floor confirmation, and stand-back-up keyframes (up to 16 frames, 30-day TTL, zero raw unblurred persistence) with per-frame phase, caption, timestamp, and normalized detection box metadata.
  - Interactive `AlertFramePlayer` on `/incidents` and `/ack/[token]` with Play/Pause replay, `0.5x`/`1x`/`2x` speed selector, timeline scrubber, thumbnail filmstrip, keyboard shortcuts, and toggleable person detection box overlay.

### Phase 3 — Commercialization, Multi-Vendor & B2B Scale (Completed — Core Onboarding, Fleet Portal & Multi-Vendor Registration)

- **Guided 3-Step Home Setup Wizard (`/setup` + `POST /v1/homes/{home_id}/cameras/register`):**
  - Step 1: Connect existing Ring cameras via OAuth OR register LAN RTSP / ONVIF and Local Edge Bridge cameras with strict video-only enforcement (zero vendor lock-in per ADR-005).
  - Step 2: Room-by-room bed, couch, and doorway zone checklist linking directly to `/setup/zones`.
  - Step 3: Family escalation ladder quick-add, household informed consent recording, and one-click safe Fall Alert Drill.
- **Multi-Home Care Agency & Clinical RPM Fleet Portal (`/agency`):**
  - Multi-home fleet overview pulling live status and `GET /v1/rpm/homes/{home_id}/mobility` metrics across every monitored residence, with 7d/28d window toggles, one-click JSON export, and copyable EHR/RPM API snippets.
- **Whole-Home Plan & Camera Usage Metering (`/legal`):**
  - Displays flat whole-home entitlement (`$14.99/mo`, up to 8 cameras), billing provider (`Ring App Store` / `Stripe`), and live connected-camera capacity meter.
- **Next Up:** Live Stripe Checkout / Customer Portal webhooks and zero-touch local edge appliance hardware pairing.

