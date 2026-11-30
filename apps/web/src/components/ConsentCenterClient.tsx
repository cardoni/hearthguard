"use client";

import { useCallback, useEffect, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { useAuth } from "@/context/AuthContext";
import {
  type ConsentRecordSummary,
  type ConsentType,
  fetchHomeConsents,
  recordHomeConsent,
} from "@/lib/api";

const CONSENT_OPTIONS: { value: ConsentType; label: string }[] = [
  { value: "resident_monitoring", label: "Resident Informed Consent (Video-Only Monitoring)" },
  {
    value: "caregiver_notice",
    label: "Visiting Caregiver Notice (Non-Biometric Arrival/Departure)",
  },
  { value: "privacy_policy", label: "Privacy Policy (2026-11-v1)" },
  {
    value: "terms_of_service",
    label: "Terms of Service — General-Wellness / Not 911 (2026-11-v1)",
  },
];

export function ConsentCenterClient() {
  const { activeHomeId, activeHome, accessToken, principal } = useAuth();
  const [consentType, setConsentType] = useState<ConsentType>("resident_monitoring");
  const [acceptedBy, setAcceptedBy] = useState("");
  const [consents, setConsents] = useState<ConsentRecordSummary[]>([]);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const canWrite = Boolean(principal?.can_write);

  const loadConsents = useCallback(async () => {
    if (!activeHomeId || !accessToken) return;
    try {
      const rows = await fetchHomeConsents(activeHomeId, accessToken);
      setConsents(rows);
      setError(null);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to load consent ledger.");
    }
  }, [activeHomeId, accessToken]);

  useEffect(() => {
    void loadConsents();
  }, [loadConsents]);

  async function handleSubmit() {
    if (!activeHomeId || !accessToken || !acceptedBy.trim()) {
      setError("Enter the role or name acknowledging consent before submitting.");
      return;
    }
    setSubmitting(true);
    setError(null);
    setStatusMsg(null);
    try {
      await recordHomeConsent(
        activeHomeId,
        {
          consent_type: consentType,
          policy_version: "2026-11-v1",
          accepted_by: acceptedBy.trim(),
        },
        accessToken
      );
      setAcceptedBy("");
      setStatusMsg(`Recorded '${consentType}' acknowledgement for ${activeHome?.display_name ?? activeHomeId}.`);
      await loadConsents();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to record consent.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthenticatedPageGate
      pageTitle="Privacy, General-Wellness Notice & Household Consent"
      pageDescription="Review video-only privacy guardrails and manage immutable household consent records."
    >
      <section aria-labelledby="legal-heading">
        <div className="page-header">
          <div>
            <h1 id="legal-heading">Privacy, General-Wellness Notice &amp; Household Consent</h1>
            <p className="page-subtitle">
              Home: <strong>{activeHome?.display_name}</strong>
            </p>
          </div>
        </div>

        <div className="card">
          <h2 style={{ marginTop: 0 }}>Mandatory Legal &amp; Privacy Guardrails</h2>
          <ul style={{ marginBottom: 0 }}>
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

        {error && (
          <div className="banner banner-danger" role="alert">
            {error}
          </div>
        )}
        {statusMsg && (
          <div className="banner banner-ok" role="status" aria-live="polite">
            {statusMsg}
          </div>
        )}

        {canWrite && (
          <div className="card">
            <h2 style={{ marginTop: 0 }}>Record Household Consent or Caregiver Notice</h2>
            <div className="actions-grid two-col" style={{ marginTop: 0 }}>
              <label htmlFor="consent-type-select">
                <span className="muted">Consent / Notice Type</span>
                <select
                  id="consent-type-select"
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
              <label htmlFor="consent-accepted-by">
                <span className="muted">Acknowledged By (Role or Initials)</span>
                <input
                  id="consent-accepted-by"
                  type="text"
                  className="field-input"
                  value={acceptedBy}
                  onChange={(e) => setAcceptedBy(e.target.value)}
                  placeholder="e.g. Resident / POA"
                />
              </label>
            </div>
            <div className="actions-grid">
              <button
                type="button"
                id="record-consent-btn"
                className="btn btn-primary"
                onClick={handleSubmit}
                disabled={submitting}
              >
                {submitting ? "Recording..." : "Record Immutable Acknowledgement"}
              </button>
            </div>
          </div>
        )}

        <div className="card">
          <h2 style={{ marginTop: 0 }}>Recorded Consent Ledger ({consents.length})</h2>
          {consents.length === 0 ? (
            <p className="muted" style={{ margin: 0 }}>
              No consent acknowledgements recorded for this home yet.
            </p>
          ) : (
            <ul className="clean-list">
              {consents.map((c) => (
                <li key={c.consent_id}>
                  <strong>{c.consent_type}</strong> (v{c.policy_version}) &mdash; Acknowledged by{" "}
                  <strong>{c.accepted_by}</strong> on{" "}
                  {new Date(c.accepted_at_ms).toLocaleString([], {
                    year: "numeric",
                    month: "short",
                    day: "numeric",
                    hour: "numeric",
                    minute: "2-digit",
                  })}
                </li>
              ))}
            </ul>
          )}
        </div>
      </section>
    </AuthenticatedPageGate>
  );
}
