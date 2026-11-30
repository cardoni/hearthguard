# HearthGuard Terms of Service, Resident Consent & Caregiver Notice Templates

> **Template Notice:** These templates reflect HearthGuard's exact product framing and technical guarantees. Have legal counsel review and adapt them for your jurisdiction before commercial deployment.

**Policy Version:** `2026-11-v1`

---

## Part A: Terms of Service — Key Safety & General-Wellness Disclosures

### 1. General-Wellness Monitoring Only (Not a Medical Device)
HearthGuard is a **general-wellness household safety notification service**. It is **not** an FDA-cleared medical device, is not intended to diagnose, treat, cure, or prevent any disease or medical condition, and is not a substitute for in-person caregiving or professional medical supervision.

### 2. HearthGuard Never Calls 911 Automatically
HearthGuard alerts your designated family contacts via Push, SMS, and automated Voice calls. **HearthGuard does not automatically contact 911, EMS, police, or fire departments.** If a resident may be injured or in immediate danger, a human contact must dial 911 directly.

### 3. Known Limitations of Camera-Based Monitoring
Camera-based fall and inactivity detection depends on reliable home Wi-Fi, camera power, unobstructed camera placement, active camera cloud subscriptions (where required by the camera vendor), and third-party notification carriers (SMS/voice). False alarms and missed events can occur (for example, in unmonitored rooms, behind opaque furniture, or during power/internet outages).

### 4. Household Authority & Consent Obligation
By connecting cameras to HearthGuard, the account holder represents that:
- They have lawful authority over the premises and connected cameras;
- The monitored resident has been clearly informed and has given affirmative consent (see Part B); and
- Visiting caregivers and regular household helpers have been provided written notice of video-only monitoring (see Part C).
- No cameras are placed inside bathrooms or private changing spaces (HearthGuard uses **hallway doorway zones outside the bathroom** for solo bathroom dwell timers).

---

## Part B: Resident Informed Consent Form (Plain-Language)

**Home ID:** `______________________`  
**Policy Version:** `2026-11-v1`

I understand and agree to the following about HearthGuard safety monitoring in my home:

1. **Why it is used:** HearthGuard watches selected common living areas to alert my chosen family contacts if I appear to fall and remain on the floor, or if my normal daily activity is unexpectedly missing.
2. **Video only — no audio:** HearthGuard **never records or listens to audio**.
3. **Faces are blurred & no bathrooms:** HearthGuard does not use cameras inside bathrooms and automatically blurs faces before saving any alert picture for my family to check on me.
4. **Who sees alerts:** Only the family contacts listed on my account receive alerts. Every view of an alert image is logged.
5. **Not 911:** HearthGuard notifies my family; it does **not** automatically call 911.
6. **My right to stop at any time:** I can ask my family or contact support to pause or turn off monitoring at any time.

- **Resident Name / Authorized Representative:** `___________________________`
- **Date:** `___________________________`
- **Recorded in HearthGuard via:** `POST /v1/homes/{home_id}/consent` (`consent_type="resident_monitoring"`)

---

## Part C: Caregiver & Household Helper Notice (Non-Biometric Monitoring)

**Notice to Visiting Caregivers & Household Helpers:**

This residence uses HearthGuard, a **video-only** senior safety monitoring system in designated common areas to help protect the resident from falls and prolonged unattended incidents.

- **No Audio Recording:** HearthGuard strictly disables audio capture.
- **No Facial Recognition or Surveillance Scoring:** HearthGuard does **not** use facial recognition, biometric identification, or employee performance/behavior scoring.
- **Arrival & Departure Log Only:** When a second person enters through a configured entry doorway, HearthGuard records only anonymous household visit arrival time, departure time, and visit duration so the family knows scheduled care visits occurred.
- **Automatic Suppression During Visits:** Solo-resident fall/inactivity rules pause automatically while a caregiver is present in the home.
- **No Cameras in Bathrooms:** Monitoring is limited to designated common living spaces and hallway thresholds.

Recorded via `POST /v1/homes/{home_id}/consent` (`consent_type="caregiver_notice"`).
