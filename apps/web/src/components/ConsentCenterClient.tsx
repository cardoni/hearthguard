"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { useAuth } from "@/context/AuthContext";
import {
  type ConsentRecordSummary,
  type ConsentType,
  type HomeEntitlementSummary,
  fetchHomeConsents,
  fetchHomeDashboard,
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

function consentLabel(val: string): string {
  return CONSENT_OPTIONS.find((o) => o.value === val)?.label ?? val;
}

export function ConsentCenterClient() {
  const { activeHomeId, activeHome, accessToken, principal } = useAuth();
  const [consentType, setConsentType] = useState<ConsentType>("resident_monitoring");
  const [acceptedBy, setAcceptedBy] = useState("");
  const [consents, setConsents] = useState<ConsentRecordSummary[]>([]);
  const [entitlement, setEntitlement] = useState<HomeEntitlementSummary | null>(null);
  const [cameraCount, setCameraCount] = useState(0);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const canWrite = Boolean(principal?.can_write);

  const loadConsents = useCallback(async () => {
    if (!activeHomeId || !accessToken) return;
    try {
      const [rows, dash] = await Promise.all([
        fetchHomeConsents(activeHomeId, accessToken),
        fetchHomeDashboard(activeHomeId, accessToken).catch(() => null),
      ]);
      setConsents(rows);
      if (dash) {
        setEntitlement(dash.entitlement);
        setCameraCount(dash.cameras.length);
      }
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
      setError("Enter the role or initials acknowledging consent before submitting.");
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
      setStatusMsg(
        `Recorded "${consentLabel(consentType)}" for ${activeHome?.display_name ?? activeHomeId}.`
      );
      await loadConsents();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to record consent.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthenticatedPageGate
      pageTitle="Privacy, Dignity & Consent Center"
      pageDescription="Review video-only privacy guarantees, manage household consent records, and check your whole-home plan."
    >
      <section aria-labelledby="legal-heading">
        <div className="page-header">
          <div>
            <span className="page-eyebrow">Privacy &amp; Dignity</span>
            <h1 id="legal-heading">Privacy &amp; Household Consent</h1>
            <p className="page-subtitle">
              Home: <strong>{activeHome?.display_name}</strong>
            </p>
          </div>
          <Link href="/care?tab=rules" className="btn btn-secondary btn-sm btn-pill">
            Retention &amp; Alert Controls
          </Link>
        </div>

        <div className="pipeline-flow">
          <div className="pipeline-step">
            <div className="pipeline-step-num">CA Penal Code &sect;632</div>
            <div className="pipeline-step-title">Strictly Video-Only</div>
            <p className="small-dim" style={{ margin: 0 }}>
              Zero microphone, audio, or two-way talk streams are ever requested or decoded.
            </p>
          </div>
          <div className="pipeline-step">
            <div className="pipeline-step-num">CCPA / CPRA / BIPA</div>
            <div className="pipeline-step-title">Zero Biometrics</div>
            <p className="small-dim" style={{ margin: 0 }}>
              Anonymous body posture only. No facial recognition, no biometrics, and no caregiver
              scoring.
            </p>
          </div>
          <div className="pipeline-step">
            <div className="pipeline-step-num">In-Memory Redaction</div>
            <div className="pipeline-step-title">Faces Blurred First</div>
            <p className="small-dim" style={{ margin: 0 }}>
              Alert snapshots blur detected faces before persistence and expire automatically.
            </p>
          </div>
          <div className="pipeline-step">
            <div className="pipeline-step-num">General Wellness</div>
            <div className="pipeline-step-title">Never Calls 911</div>
            <p className="small-dim" style={{ margin: 0 }}>
              Alerts designated family contacts only &mdash; always call 911 directly in an
              emergency.
            </p>
          </div>
        </div>

        {entitlement && (
          <div className="card">
            <div className="card-header-row" style={{ marginBottom: "0.5rem" }}>
              <div>
                <h2 style={{ margin: 0 }}>Whole-Home Plan &amp; Billing</h2>
                <span className="small-dim">
                  Billing provider: <code className="code-chip">{entitlement.billing_provider}</code>{" "}
                  &bull; Plan: <strong>{entitlement.plan_tier}</strong>
                </span>
              </div>
              <span className={`status-badge ${entitlement.allowed ? "status-ok" : "status-warn"}`}>
                {entitlement.entitlement_status}
              </span>
            </div>
            <p className="muted" style={{ margin: "0 0 0.7rem" }}>
              Flat whole-home rate: <strong>${(entitlement.monthly_price_cents / 100).toFixed(2)}/mo</strong>{" "}
              for up to <strong>{entitlement.max_cameras} cameras</strong> &mdash; zero per-camera
              surcharges.
            </p>
            <div style={{ marginBottom: "0.85rem" }}>
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  fontSize: "0.84rem",
                  marginBottom: "0.25rem",
                }}
              >
                <span>Connected Cameras</span>
                <strong className="tabular-nums">
                  {cameraCount} / {entitlement.max_cameras} included
                </strong>
              </div>
              <div
                style={{
                  height: 8,
                  borderRadius: 999,
                  background: "var(--surface-soft)",
                  overflow: "hidden",
                }}
              >
                <div
                  style={{
                    height: "100%",
                    width: `${Math.min(100, Math.round((cameraCount / Math.max(1, entitlement.max_cameras)) * 100))}%`,
                    background: "var(--brand-sage)",
                    borderRadius: 999,
                  }}
                />
              </div>
            </div>
            <div className="inline-actions">
              <Link href="/setup" className="btn btn-secondary btn-sm btn-pill">
                Add Ring or LAN Camera
              </Link>
              <Link href="/pricing" className="btn btn-ghost btn-sm">
                Compare Plans &rarr;
              </Link>
            </div>
          </div>
        )}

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

        <div className="two-col-layout">
          {canWrite && (
            <div className="card">
              <h2 style={{ marginTop: 0 }}>Record Household Consent or Caregiver Notice</h2>
              <p className="small-dim" style={{ marginTop: 0 }}>
                Every person living in or regularly caring for the home should know video-only
                monitoring is active.
              </p>
              <label htmlFor="consent-type-select" style={{ display: "block", marginBottom: "0.75rem" }}>
                <span className="muted">Consent or Notice Type</span>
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
              <label htmlFor="consent-accepted-by" style={{ display: "block" }}>
                <span className="muted">Acknowledged By (Role or Initials)</span>
                <input
                  id="consent-accepted-by"
                  type="text"
                  className="field-input"
                  value={acceptedBy}
                  onChange={(e) => setAcceptedBy(e.target.value)}
                  placeholder="e.g. Resident / Family POA"
                />
              </label>
              <div className="inline-actions" style={{ marginTop: "1rem" }}>
                <button
                  type="button"
                  id="record-consent-btn"
                  className="btn btn-primary btn-pill"
                  onClick={handleSubmit}
                  disabled={submitting}
                >
                  {submitting ? "Recording..." : "Record Immutable Acknowledgement"}
                </button>
              </div>
            </div>
          )}

          <div className="card">
            <h2 style={{ marginTop: 0 }}>Household Consent Ledger ({consents.length})</h2>
            {consents.length === 0 ? (
              <p className="muted" style={{ margin: 0 }}>
                No consent acknowledgements recorded for this home yet.
              </p>
            ) : (
              <ul className="clean-list">
                {consents.map((c) => (
                  <li key={c.consent_id}>
                    <strong>{consentLabel(c.consent_type)}</strong>
                    <div className="small-dim">
                      v{c.policy_version} &bull; Acknowledged by <strong>{c.accepted_by}</strong> on{" "}
                      {new Date(c.accepted_at_ms).toLocaleString([], {
                        year: "numeric",
                        month: "short",
                        day: "numeric",
                        hour: "numeric",
                        minute: "2-digit",
                      })}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </section>
    </AuthenticatedPageGate>
  );
}
