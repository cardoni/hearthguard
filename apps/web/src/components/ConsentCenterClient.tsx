"use client";

import { useState } from "react";
import {
  type ConsentRecordSummary,
  type ConsentType,
  fetchHomeConsents,
  recordHomeConsent,
} from "@/lib/api";

const CONSENT_OPTIONS: { value: ConsentType; label: string }[] = [
  { value: "resident_monitoring", label: "Resident Informed Consent (Video-Only Monitoring)" },
  { value: "caregiver_notice", label: "Visiting Caregiver Notice (Non-Biometric Arrival/Departure)" },
  { value: "privacy_policy", label: "Privacy Policy (2026-11-v1)" },
  { value: "terms_of_service", label: "Terms of Service — General-Wellness / Not 911 (2026-11-v1)" },
];

export function ConsentCenterClient() {
  const [homeId, setHomeId] = useState("home_demo");
  const [accessToken, setAccessToken] = useState("");
  const [consentType, setConsentType] = useState<ConsentType>("resident_monitoring");
  const [acceptedBy, setAcceptedBy] = useState("");
  const [consents, setConsents] = useState<ConsentRecordSummary[]>([]);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit() {
    if (!accessToken.trim() || !acceptedBy.trim()) {
      setStatusMsg("Enter both Access Token and Accepted By name/role before recording consent.");
      return;
    }
    setSubmitting(true);
    setStatusMsg(null);
    try {
      await recordHomeConsent(
        homeId.trim(),
        {
          consent_type: consentType,
          policy_version: "2026-11-v1",
          accepted_by: acceptedBy.trim(),
        },
        accessToken.trim()
      );
      const updated = await fetchHomeConsents(homeId.trim(), accessToken.trim());
      setConsents(updated);
      setStatusMsg(`Recorded '${consentType}' acknowledgement for ${homeId}.`);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "Failed to record consent.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <section aria-labelledby="legal-heading">
      <div className="card">
        <h1 id="legal-heading" style={{ marginTop: 0 }}>
          Privacy, General-Wellness Notice &amp; Household Consent
        </h1>
        <ul>
          <li>
            <strong>Video-only (CA Penal Code &sect; 632):</strong> Zero microphone, audio, or
            two-way talk permissions are ever requested or decoded.
          </li>
          <li>
            <strong>Zero biometrics (CCPA/CPRA &amp; BIPA):</strong> Anonymous 17-point COCO body
            pose only. Zero facial recognition, voiceprints, or caregiver performance scoring.
          </li>
          <li>
            <strong>Face-blurred alerts &amp; 30-day TTL:</strong> Faces are blurred in memory
            before incident stills are stored, and frames expire automatically after 30 days.
          </li>
          <li>
            <strong>General-wellness only (Not 911):</strong> HearthGuard alerts designated family
            contacts and never auto-dials 911.
          </li>
        </ul>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Record Household Consent or Caregiver Notice</h2>
        <div className="actions-grid two-col">
          <label>
            <span className="muted">Home ID</span>
            <input
              type="text"
              className="field-input"
              value={homeId}
              onChange={(e) => setHomeId(e.target.value)}
            />
          </label>
          <label>
            <span className="muted">Access Token (Home Token or Admin Key)</span>
            <input
              type="password"
              className="field-input"
              value={accessToken}
              onChange={(e) => setAccessToken(e.target.value)}
              placeholder="hg_home_... or Admin Key"
            />
          </label>
        </div>

        <div className="actions-grid two-col" style={{ marginTop: "0.75rem" }}>
          <label>
            <span className="muted">Consent / Notice Type</span>
            <select
              className="field-input"
              value={consentType}
              onChange={(e) => setConsentType(e.target.value as ConsentType)}
            >
              {CONSENT_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span className="muted">Acknowledged By (Role or Name)</span>
            <input
              type="text"
              className="field-input"
              value={acceptedBy}
              onChange={(e) => setAcceptedBy(e.target.value)}
              placeholder="e.g., Resident or Primary Account Holder"
            />
          </label>
        </div>

        <div className="actions-grid" style={{ marginTop: "0.75rem" }}>
          <button
            type="button"
            className="btn btn-ok"
            onClick={handleSubmit}
            disabled={submitting}
          >
            {submitting ? "Recording Consent..." : "Record Consent Acknowledgement"}
          </button>
        </div>

        {statusMsg && (
          <p role="status" aria-live="polite" style={{ marginTop: "0.75rem" }}>
            {statusMsg}
          </p>
        )}

        {consents.length > 0 && (
          <div style={{ marginTop: "1rem" }}>
            <h3>Recorded Acknowledgements ({consents.length})</h3>
            <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
              {consents.map((c) => (
                <li
                  key={c.consent_id}
                  style={{ padding: "0.5rem 0", borderBottom: "1px solid #334155" }}
                >
                  <strong>{c.consent_type}</strong> ({c.policy_version}) &mdash; {c.accepted_by}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </section>
  );
}
