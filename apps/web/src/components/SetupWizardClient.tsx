"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { useAuth } from "@/context/AuthContext";
import {
  type CameraSummary,
  type ConsentRecordSummary,
  type ContactItem,
  fetchHomeCameras,
  fetchHomeConsents,
  fetchHomeContacts,
  recordHomeConsent,
  registerHomeCamera,
  runHomeSimulation,
  startHomeRingOAuth,
  syncHomeRingDevices,
  upsertHomeContact,
} from "@/lib/api";

export function SetupWizardClient() {
  const { activeHomeId, activeHome, accessToken, principal, refreshSession } = useAuth();
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [cameras, setCameras] = useState<CameraSummary[]>([]);
  const [contacts, setContacts] = useState<ContactItem[]>([]);
  const [consents, setConsents] = useState<ConsentRecordSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Non-Ring LAN RTSP / Local Edge camera form
  const [roomName, setRoomName] = useState("Living Room");
  const [provider, setProvider] = useState<"lan_rtsp" | "edge_device">("lan_rtsp");
  const [powerSource, setPowerSource] = useState<"wired" | "battery">("wired");

  // Quick contact form
  const [contactName, setContactName] = useState("");
  const [contactPhone, setContactPhone] = useState("");
  const [consentBy, setConsentBy] = useState("");

  const canWrite = Boolean(principal?.can_write);

  const loadState = useCallback(async () => {
    if (!activeHomeId || !accessToken) return;
    setLoading(true);
    try {
      const [cams, cts, cons] = await Promise.all([
        fetchHomeCameras(activeHomeId, accessToken),
        fetchHomeContacts(activeHomeId, accessToken),
        fetchHomeConsents(activeHomeId, accessToken),
      ]);
      setCameras(cams);
      setContacts(cts);
      setConsents(cons);
      setError(null);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to load setup checklist.");
    } finally {
      setLoading(false);
    }
  }, [activeHomeId, accessToken]);

  useEffect(() => {
    void loadState();
  }, [loadState]);

  async function handleConnectRing() {
    if (!activeHomeId || !accessToken) return;
    setBusy("ring-oauth");
    setError(null);
    try {
      const res = await startHomeRingOAuth(activeHomeId, accessToken);
      window.open(res.authorize_url, "_blank", "noopener,noreferrer");
      setNotice("Opened Ring sign-in in a new tab. Once linked, click Sync Ring Cameras below.");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to start Ring OAuth.");
    } finally {
      setBusy(null);
    }
  }

  async function handleSyncRing() {
    if (!activeHomeId || !accessToken) return;
    setBusy("ring-sync");
    setError(null);
    try {
      const res = await syncHomeRingDevices(activeHomeId, accessToken);
      setNotice(`Synced ${res.camera_count} Ring camera(s) for ${activeHome?.display_name}.`);
      await Promise.all([loadState(), refreshSession()]);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Ring camera sync failed.");
    } finally {
      setBusy(null);
    }
  }

  async function handleRegisterCustomCamera(e: React.FormEvent) {
    e.preventDefault();
    if (!activeHomeId || !accessToken || !roomName.trim()) return;
    setBusy("register-cam");
    setError(null);
    setNotice(null);
    try {
      const res = await registerHomeCamera(
        activeHomeId,
        {
          room_name: roomName.trim(),
          provider,
          power_source: powerSource,
        },
        accessToken
      );
      setNotice(
        `Registered "${res.room_name}" (${res.provider}) with strict video-only enforcement. Proceed to Step 2 to mark room zones.`
      );
      setRoomName("");
      await Promise.all([loadState(), refreshSession()]);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to register camera.");
    } finally {
      setBusy(null);
    }
  }

  async function handleQuickContact(e: React.FormEvent) {
    e.preventDefault();
    if (!activeHomeId || !accessToken || !contactName.trim()) return;
    setBusy("add-contact");
    setError(null);
    try {
      await upsertHomeContact(
        activeHomeId,
        {
          display_name: contactName.trim(),
          phone_e164: contactPhone.trim() || null,
          priority_order: contacts.length + 1,
          channels: ["push", "sms", "voice"],
          enabled: true,
        },
        accessToken
      );
      setContactName("");
      setContactPhone("");
      setNotice("Added family alert contact to your escalation ladder.");
      await loadState();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to add contact.");
    } finally {
      setBusy(null);
    }
  }

  async function handleRecordConsent() {
    if (!activeHomeId || !accessToken || !consentBy.trim()) {
      setError("Enter your name or initials to record resident informed consent.");
      return;
    }
    setBusy("consent");
    setError(null);
    try {
      await recordHomeConsent(
        activeHomeId,
        {
          consent_type: "resident_monitoring",
          policy_version: "2026-11-v1",
          accepted_by: consentBy.trim(),
        },
        accessToken
      );
      setConsentBy("");
      setNotice("Recorded resident informed consent (video-only, zero audio, zero biometrics).");
      await loadState();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to record consent.");
    } finally {
      setBusy(null);
    }
  }

  async function handleTestFallDrill() {
    if (!activeHomeId || !accessToken) return;
    setBusy("drill");
    setError(null);
    try {
      await runHomeSimulation(activeHomeId, { scenario: "fall_drill" }, accessToken);
      setNotice(
        "Test Fall Drill completed! Open Safety Alerts to replay the captured face-blurred frames and verify family response."
      );
      await refreshSession();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to run drill.");
    } finally {
      setBusy(null);
    }
  }

  const hasCameras = cameras.length > 0;
  const hasZones = cameras.some((c) => c.zones.length > 0);
  const hasContacts = contacts.length > 0;
  const hasConsent = consents.some((c) => c.consent_type === "resident_monitoring");

  return (
    <AuthenticatedPageGate
      pageTitle="Guided Home Setup"
      pageDescription="Connect Ring or LAN RTSP / Edge cameras, mark room furniture & doorways, and configure your family alert ladder in 3 simple steps."
    >
      <section aria-labelledby="setup-heading">
        <div className="page-header">
          <div>
            <span className="page-eyebrow">5-Minute Setup Wizard</span>
            <h1 id="setup-heading">Set Up {activeHome?.display_name ?? "Your Home"}</h1>
            <p className="page-subtitle">
              Works with Ring cameras, standard LAN RTSP / ONVIF cameras, and local edge bridges
              &mdash; always strictly video-only with zero audio capture.
            </p>
          </div>
          <Link href="/dashboard" className="btn btn-secondary btn-sm btn-pill">
            Back to Today
          </Link>
        </div>

        {/* 3-Step Progress Tabs */}
        <div className="pipeline-flow" role="tablist" aria-label="Setup steps">
          <button
            type="button"
            role="tab"
            aria-selected={step === 1}
            className="pipeline-step"
            onClick={() => setStep(1)}
            style={{
              textAlign: "left",
              cursor: "pointer",
              borderColor: step === 1 ? "var(--brand-terracotta)" : undefined,
            }}
          >
            <div className="pipeline-step-num">Step 1 {hasCameras ? "✓" : ""}</div>
            <div className="pipeline-step-title">Connect Cameras ({cameras.length})</div>
            <div className="small-dim">Ring OAuth or LAN RTSP / Edge</div>
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={step === 2}
            className="pipeline-step"
            onClick={() => setStep(2)}
            style={{
              textAlign: "left",
              cursor: "pointer",
              borderColor: step === 2 ? "var(--brand-terracotta)" : undefined,
            }}
          >
            <div className="pipeline-step-num">Step 2 {hasZones ? "✓" : ""}</div>
            <div className="pipeline-step-title">Mark Room Zones</div>
            <div className="small-dim">Beds, couches &amp; doorways</div>
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={step === 3}
            className="pipeline-step"
            onClick={() => setStep(3)}
            style={{
              textAlign: "left",
              cursor: "pointer",
              borderColor: step === 3 ? "var(--brand-terracotta)" : undefined,
            }}
          >
            <div className="pipeline-step-num">
              Step 3 {hasContacts && hasConsent ? "✓" : ""}
            </div>
            <div className="pipeline-step-title">Family Ladder &amp; Test</div>
            <div className="small-dim">Contacts, consent &amp; safe drill</div>
          </button>
        </div>

        {error && (
          <div className="banner banner-danger" role="alert">
            {error}
          </div>
        )}
        {notice && (
          <div className="banner banner-ok" role="status" aria-live="polite">
            {notice}{" "}
            {notice.includes("Safety Alerts") && (
              <Link href="/incidents" style={{ fontWeight: 700, marginLeft: "0.4rem" }}>
                Open Safety Alerts &rarr;
              </Link>
            )}
          </div>
        )}

        {step === 1 && (
          <div className="two-col-layout">
            <div className="card">
              <span className="status-badge status-ok" style={{ marginBottom: "0.5rem" }}>
                Option A &bull; Existing Ring Cameras
              </span>
              <h2 style={{ marginTop: 0 }}>Connect Ring Account</h2>
              <p className="muted">
                Use the Ring cameras already in your loved one&rsquo;s home. HearthGuard uses
                Ring&rsquo;s official OAuth Partner API with strict video-only enforcement.
              </p>
              {canWrite && (
                <div className="inline-actions">
                  <button
                    type="button"
                    className="btn btn-primary btn-pill"
                    onClick={handleConnectRing}
                    disabled={busy !== null}
                  >
                    {busy === "ring-oauth" ? "Opening Ring..." : "Connect Ring Account"}
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary btn-pill"
                    onClick={handleSyncRing}
                    disabled={busy !== null}
                  >
                    {busy === "ring-sync" ? "Syncing..." : "Sync Ring Cameras"}
                  </button>
                </div>
              )}
              <p className="small-dim" style={{ marginTop: "0.9rem", marginBottom: 0 }}>
                Wired Indoor Cams are recommended for continuous floor checks without battery
                throttling.
              </p>
            </div>

            <div className="card">
              <span className="status-badge" style={{ marginBottom: "0.5rem" }}>
                Option B &bull; Zero Vendor Lock-In (ADR-005)
              </span>
              <h2 style={{ marginTop: 0 }}>Register LAN RTSP / Local Edge Camera</h2>
              <p className="muted">
                Using Reolink, UniFi, Tapo, or a local HearthGuard Edge Bridge? Register any
                standard video-only camera directly into your whole-home plan.
              </p>
              {canWrite ? (
                <form onSubmit={handleRegisterCustomCamera}>
                  <label className="field-label" htmlFor="setup-room-name">
                    Room Name
                  </label>
                  <input
                    id="setup-room-name"
                    className="text-input"
                    value={roomName}
                    onChange={(e) => setRoomName(e.target.value)}
                    placeholder="e.g., Living Room, Kitchen, Hallway"
                    required
                  />
                  <div className="two-col-layout" style={{ gap: "0.75rem", marginTop: "0.75rem" }}>
                    <div>
                      <label className="field-label" htmlFor="setup-provider">
                        Camera Type
                      </label>
                      <select
                        id="setup-provider"
                        className="text-input"
                        value={provider}
                        onChange={(e) => setProvider(e.target.value as "lan_rtsp" | "edge_device")}
                      >
                        <option value="lan_rtsp">LAN RTSP / ONVIF Camera</option>
                        <option value="edge_device">Local Edge Bridge (Zero Cloud Video)</option>
                      </select>
                    </div>
                    <div>
                      <label className="field-label" htmlFor="setup-power">
                        Power Source
                      </label>
                      <select
                        id="setup-power"
                        className="text-input"
                        value={powerSource}
                        onChange={(e) => setPowerSource(e.target.value as "wired" | "battery")}
                      >
                        <option value="wired">Plug-In / Wired (Recommended)</option>
                        <option value="battery">Battery</option>
                      </select>
                    </div>
                  </div>
                  <div style={{ marginTop: "0.9rem" }}>
                    <button
                      type="submit"
                      className="btn btn-primary btn-pill"
                      disabled={busy !== null}
                    >
                      {busy === "register-cam" ? "Adding Camera..." : "Add Camera"}
                    </button>
                  </div>
                </form>
              ) : (
                <p className="small-dim">Read-only session; ask a family admin to register cameras.</p>
              )}
            </div>
          </div>
        )}

        {step === 2 && (
          <div className="card">
            <div className="card-header-row">
              <div>
                <h2 style={{ margin: 0 }}>Mark Beds, Couches &amp; Doorways</h2>
                <p className="muted" style={{ margin: "0.25rem 0 0" }}>
                  Marking beds and couches tells HearthGuard that lying down there is normal rest
                  &mdash; eliminating false alarms while keeping open floors protected.
                </p>
              </div>
              <button
                type="button"
                className="btn btn-primary btn-sm btn-pill"
                onClick={() => setStep(3)}
              >
                Continue to Step 3 &rarr;
              </button>
            </div>

            {loading ? (
              <p className="muted">Loading cameras...</p>
            ) : cameras.length === 0 ? (
              <div className="banner banner-warn">
                No cameras connected yet. Go back to Step 1 to connect Ring or register a LAN
                camera.
              </div>
            ) : (
              <ul className="clean-list">
                {cameras.map((cam) => (
                  <li
                    key={cam.camera_id}
                    style={{
                      display: "flex",
                      flexWrap: "wrap",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: "0.75rem",
                      padding: "0.85rem 0",
                      borderBottom: "1px solid var(--border-subtle)",
                    }}
                  >
                    <div>
                      <strong>{cam.room_name}</strong>{" "}
                      <span className="small-dim">
                        ({cam.provider} &bull; {cam.power_source})
                      </span>
                      <div className="small-dim">
                        {cam.zones.length > 0
                          ? `${cam.zones.length} zone(s) configured`
                          : "No zones drawn yet — recommended for beds/couches"}
                      </div>
                    </div>
                    <Link
                      href={`/setup/zones?camera=${encodeURIComponent(cam.camera_id)}`}
                      className="btn btn-secondary btn-sm btn-pill"
                    >
                      {cam.zones.length > 0 ? "Edit Zones" : "Draw Zones"} &rarr;
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}

        {step === 3 && (
          <div className="two-col-layout">
            <div className="card">
              <h2 style={{ marginTop: 0 }}>Family Alert Ladder ({contacts.length})</h2>
              <p className="muted" style={{ marginTop: 0 }}>
                Urgent alerts escalate sequentially (Push/SMS &rarr; Voice Call with Press-1
                confirmation &rarr; Backup Contact) until someone answers.
              </p>
              {canWrite && (
                <form onSubmit={handleQuickContact} style={{ marginBottom: "1rem" }}>
                  <label className="field-label" htmlFor="setup-contact-name">
                    Contact Name
                  </label>
                  <input
                    id="setup-contact-name"
                    className="text-input"
                    value={contactName}
                    onChange={(e) => setContactName(e.target.value)}
                    placeholder="e.g., Primary Family Contact"
                    required
                  />
                  <label
                    className="field-label"
                    htmlFor="setup-contact-phone"
                    style={{ marginTop: "0.65rem" }}
                  >
                    Mobile Phone (E.164, e.g. +15551234567)
                  </label>
                  <input
                    id="setup-contact-phone"
                    className="text-input"
                    value={contactPhone}
                    onChange={(e) => setContactPhone(e.target.value)}
                    placeholder="+15551234567"
                  />
                  <div style={{ marginTop: "0.75rem" }}>
                    <button
                      type="submit"
                      className="btn btn-primary btn-sm btn-pill"
                      disabled={busy !== null}
                    >
                      {busy === "add-contact" ? "Saving..." : "Add to Escalation Ladder"}
                    </button>
                  </div>
                </form>
              )}
              {contacts.length > 0 && (
                <ul className="clean-list">
                  {contacts.map((c) => (
                    <li key={c.contact_id} className="small-dim" style={{ padding: "0.25rem 0" }}>
                      <strong>#{c.priority_order} {c.display_name}</strong>{" "}
                      {c.phone_e164 ? `(${c.phone_e164})` : ""}
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="card">
              <h2 style={{ marginTop: 0 }}>Informed Consent &amp; Safety Drill</h2>
              <p className="muted" style={{ marginTop: 0 }}>
                Record household informed consent (strictly video-only, zero audio, zero facial
                recognition) and run a safe test drill to see alert frame playback in action.
              </p>

              {hasConsent ? (
                <div className="banner banner-ok">
                  Resident informed consent is on file.{" "}
                  <Link href="/legal">View Consent Ledger</Link>
                </div>
              ) : (
                canWrite && (
                  <div style={{ marginBottom: "1rem" }}>
                    <label className="field-label" htmlFor="setup-consent-by">
                      Acknowledged By (Name or Initials)
                    </label>
                    <div className="inline-actions">
                      <input
                        id="setup-consent-by"
                        className="text-input"
                        style={{ flex: 1 }}
                        value={consentBy}
                        onChange={(e) => setConsentBy(e.target.value)}
                        placeholder="e.g., Family Admin / Resident"
                      />
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm btn-pill"
                        onClick={handleRecordConsent}
                        disabled={busy !== null}
                      >
                        {busy === "consent" ? "Saving..." : "Record Consent"}
                      </button>
                    </div>
                  </div>
                )
              )}

              {canWrite && (
                <div style={{ marginTop: "1rem", display: "flex", gap: "0.65rem", flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="btn btn-accent btn-pill"
                    onClick={handleTestFallDrill}
                    disabled={busy !== null}
                  >
                    {busy === "drill" ? "Running Fall Drill..." : "Run Safe Fall Alert Drill"}
                  </button>
                  <Link href="/dashboard" className="btn btn-primary btn-pill">
                    Finish &amp; Open Today &rarr;
                  </Link>
                </div>
              )}
            </div>
          </div>
        )}
      </section>
    </AuthenticatedPageGate>
  );
}
