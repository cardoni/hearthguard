---
trigger: always_on
---

# HearthGuard Public-Repository & Safety Engineering Rules

1. **Public Repo (`FSL-1.1-MIT`) — Zero Secrets or Personal Info:** Never commit `.env` files, real tokens/keys, personal emails, family names/relationships, live staging hostnames, real Ring device IDs, or private camera media/clips. Runtime secrets belong strictly in `flyctl secrets set` or local `.env` (gitignored).
2. **Permissive CV Licensing Only:** Use Apache-2.0 / MIT / CC-BY-4.0 COCO-only checkpoints (`RTMDet-tiny` + `RTMPose-s` + in-repo `dt`-aware ByteTrack). Never introduce AGPL Ultralytics YOLO or mixed non-commercial datasets (`aic`, `halpe`, `crowdpose`, `mpii`, `body8`, `obj365`).
3. **Hard Privacy & Legal Guardrails:**
   - **Video-only (CA Penal Code §632):** Reject audio at FFmpeg/PyAV (`allowed_media_types="video"`) and WebRTC/WHEP SDP (`m=audio` forbidden).
   - **No facial recognition or biometrics** (CCPA/CPRA/BIPA): Caregiver logs use strictly non-biometric doorway & occupancy counts.
   - **Face-blur before persistence or VLM egress**; 30-day default retention on incident frames only.
   - **FDA general-wellness positioning:** Never auto-call 911; state clearly in alerts and UI.
   - **POST-only signed ack links:** Never mutate incident state on HTTP `GET`.
4. **Ring Partner API Discipline:** Never invent unverified Ring endpoints, scopes, or payload fields; isolate assumptions inside `packages/ring_client` marked `TODO(verify)`.
5. **Verification & Cloud Deploy:** Run `ruff`, `mypy --strict`, `pytest`, `make eval`, and Alembic upgrade/downgrade before pushing. Deploy Fly.io via `--remote-only --depot=false --ha=false`.
