"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { useAuth } from "@/context/AuthContext";
import {
  type CaregiverScheduleItem,
  type ContactItem,
  type HomeTokenItem,
  createHomeToken,
  deleteCaregiverSchedule,
  deleteHomeContact,
  fetchHomeContacts,
  fetchHomeSchedules,
  fetchHomeTokens,
  revokeHomeToken,
  upsertCaregiverSchedule,
  upsertHomeContact,
} from "@/lib/api";

const WEEKDAYS = [
  { idx: 0, label: "Mon" },
  { idx: 1, label: "Tue" },
  { idx: 2, label: "Wed" },
  { idx: 3, label: "Thu" },
  { idx: 4, label: "Fri" },
  { idx: 5, label: "Sat" },
  { idx: 6, label: "Sun" },
];

export function CareAndAccessClient() {
  const { activeHomeId, activeHome, accessToken, principal } = useAuth();
  const [contacts, setContacts] = useState<ContactItem[]>([]);
  const [schedules, setSchedules] = useState<CaregiverScheduleItem[]>([]);
  const [tokens, setTokens] = useState<HomeTokenItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Contact form
  const [cName, setCName] = useState("");
  const [cPhone, setCPhone] = useState("");
  const [cPriority, setCPriority] = useState("1");
  const [cSms, setCSms] = useState(true);
  const [cVoice, setCVoice] = useState(true);

  // Caregiver schedule form
  const [sLabel, setSLabel] = useState("Morning Care Visit");
  const [sDays, setSDays] = useState<number[]>([0, 2, 4]);
  const [sStart, setSStart] = useState("09:00");
  const [sEnd, setSEnd] = useState("11:00");
  const [sGrace, setSGrace] = useState("20");

  // Family passkey form
  const [tLabel, setTLabel] = useState("Family Member Phone");
  const [tRole, setTRole] = useState<"family_admin" | "family_viewer">("family_admin");
  const [mintedToken, setMintedToken] = useState<string | null>(null);

  const canWrite = Boolean(principal?.can_write);

  const loadAll = useCallback(async () => {
    if (!activeHomeId || !accessToken) return;
    try {
      const [cList, sList, tList] = await Promise.all([
        fetchHomeContacts(activeHomeId, accessToken),
        fetchHomeSchedules(activeHomeId, accessToken),
        fetchHomeTokens(activeHomeId, accessToken),
      ]);
      setContacts(cList);
      setSchedules(sList);
      setTokens(tList);
      setError(null);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to load settings.");
    }
  }, [activeHomeId, accessToken]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  async function handleAddContact(e: FormEvent) {
    e.preventDefault();
    if (!activeHomeId || !accessToken || !cName.trim()) return;
    const channels = ["push"];
    if (cSms) channels.push("sms");
    if (cVoice) channels.push("voice");
    try {
      await upsertHomeContact(
        activeHomeId,
        {
          display_name: cName.trim(),
          phone_e164: cPhone.trim() || null,
          priority_order: Number.parseInt(cPriority, 10) || 1,
          channels,
        },
        accessToken
      );
      setCName("");
      setCPhone("");
      setNotice("Saved escalation contact.");
      await loadAll();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to add contact.");
    }
  }

  async function handleAddSchedule(e: FormEvent) {
    e.preventDefault();
    if (!activeHomeId || !accessToken || !sLabel.trim() || sDays.length === 0) return;
    try {
      await upsertCaregiverSchedule(
        activeHomeId,
        {
          label: sLabel.trim(),
          days_of_week: [...sDays].sort((a, b) => a - b),
          start_local_hhmm: sStart,
          end_local_hhmm: sEnd,
          late_grace_minutes: Number.parseInt(sGrace, 10) || 20,
          min_duration_minutes: 45,
        },
        accessToken
      );
      setNotice("Saved caregiver visit schedule.");
      await loadAll();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to save schedule.");
    }
  }

  async function handleCreatePasskey(e: FormEvent) {
    e.preventDefault();
    if (!activeHomeId || !accessToken || !tLabel.trim()) return;
    try {
      const created = await createHomeToken(
        activeHomeId,
        { role: tRole, label: tLabel.trim(), ttl_days: 90 },
        accessToken
      );
      setMintedToken(created.token);
      setNotice(`Created ${created.role} passkey '${created.label}'. Copy it below (shown once).`);
      await loadAll();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to mint passkey.");
    }
  }

  function toggleWeekday(day: number) {
    setSDays((prev) => (prev.includes(day) ? prev.filter((d) => d !== day) : [...prev, day]));
  }

  const shareUrl =
    mintedToken && typeof window !== "undefined"
      ? `${window.location.origin}/dashboard#token=${mintedToken}`
      : "";

  return (
    <AuthenticatedPageGate
      pageTitle="Escalation Contacts, Schedules & Family Passkeys"
      pageDescription="Configure who gets alerted during an incident, expected caregiver visits, and 1-click family access links."
    >
      <section aria-labelledby="care-heading">
        <div className="page-header">
          <div>
            <h1 id="care-heading">Care, Contacts &amp; Family Passkeys</h1>
            <p className="page-subtitle">
              Home: <strong>{activeHome?.display_name}</strong>
            </p>
          </div>
        </div>

        {error && (
          <div className="banner banner-danger" role="alert">
            {error}
          </div>
        )}
        {notice && (
          <div className="banner banner-ok" role="status" aria-live="polite">
            {notice}
          </div>
        )}

        <div className="two-col-layout">
          {/* Escalation Contacts */}
          <div className="card">
            <h2 style={{ marginTop: 0 }}>Escalation Contact Ladder ({contacts.length})</h2>
            <p className="small-dim">
              Fall incidents alert contacts in priority order via SMS &amp; voice DTMF (bypassing
              quiet hours) until someone acknowledges.
            </p>
            {contacts.length === 0 ? (
              <p className="muted">No escalation contacts added yet.</p>
            ) : (
              <ul className="clean-list">
                {contacts.map((c) => (
                  <li key={c.contact_id}>
                    <div className="card-header-row" style={{ marginBottom: "0.2rem" }}>
                      <span>
                        <strong>
                          #{c.priority_order} {c.display_name}
                        </strong>{" "}
                        {c.phone_e164 ? <code className="code-chip">{c.phone_e164}</code> : null}
                      </span>
                      {canWrite && (
                        <button
                          type="button"
                          className="btn btn-danger btn-sm"
                          onClick={() =>
                            activeHomeId &&
                            deleteHomeContact(activeHomeId, c.contact_id, accessToken).then(loadAll)
                          }
                        >
                          Remove
                        </button>
                      )}
                    </div>
                    <div className="small-dim">Channels: {c.channels.join(", ")}</div>
                  </li>
                ))}
              </ul>
            )}

            {canWrite && (
              <form onSubmit={handleAddContact} style={{ marginTop: "1rem" }}>
                <h3>Add Contact</h3>
                <div className="actions-grid two-col">
                  <label htmlFor="contact-name">
                    <span className="muted">Role or Label</span>
                    <input
                      id="contact-name"
                      type="text"
                      className="field-input"
                      value={cName}
                      onChange={(e) => setCName(e.target.value)}
                      placeholder="Primary Responder"
                      required
                    />
                  </label>
                  <label htmlFor="contact-phone">
                    <span className="muted">Phone (E.164)</span>
                    <input
                      id="contact-phone"
                      type="tel"
                      className="field-input"
                      value={cPhone}
                      onChange={(e) => setCPhone(e.target.value)}
                      placeholder="+15550100"
                    />
                  </label>
                </div>
                <div className="actions-grid two-col" style={{ marginTop: "0.6rem" }}>
                  <label htmlFor="contact-priority">
                    <span className="muted">Ladder Priority (1 = first)</span>
                    <input
                      id="contact-priority"
                      type="number"
                      min={1}
                      max={20}
                      className="field-input"
                      value={cPriority}
                      onChange={(e) => setCPriority(e.target.value)}
                    />
                  </label>
                  <div style={{ display: "flex", alignItems: "flex-end", gap: "1rem", paddingBottom: "0.5rem" }}>
                    <label className="inline-actions">
                      <input
                        type="checkbox"
                        checked={cSms}
                        onChange={(e) => setCSms(e.target.checked)}
                      />
                      <span>SMS</span>
                    </label>
                    <label className="inline-actions">
                      <input
                        type="checkbox"
                        checked={cVoice}
                        onChange={(e) => setCVoice(e.target.checked)}
                      />
                      <span>Voice Call</span>
                    </label>
                  </div>
                </div>
                <div className="actions-grid">
                  <button id="add-contact-submit" type="submit" className="btn btn-primary btn-sm">
                    Save Escalation Contact
                  </button>
                </div>
              </form>
            )}
          </div>

          {/* Caregiver Schedules */}
          <div className="card">
            <h2 style={{ marginTop: 0 }}>Expected Caregiver Schedules ({schedules.length})</h2>
            <p className="small-dim">
              Non-biometric arrival checks notify family if an expected visit hasn&apos;t arrived
              within the grace window.
            </p>
            {schedules.length === 0 ? (
              <p className="muted">No caregiver schedules configured.</p>
            ) : (
              <ul className="clean-list">
                {schedules.map((s) => (
                  <li key={s.schedule_id}>
                    <div className="card-header-row" style={{ marginBottom: "0.2rem" }}>
                      <strong>{s.label}</strong>
                      {canWrite && (
                        <button
                          type="button"
                          className="btn btn-danger btn-sm"
                          onClick={() =>
                            activeHomeId &&
                            deleteCaregiverSchedule(activeHomeId, s.schedule_id, accessToken).then(
                              loadAll
                            )
                          }
                        >
                          Remove
                        </button>
                      )}
                    </div>
                    <div className="small-dim">
                      {s.days_of_week.map((d) => WEEKDAYS[d]?.label ?? d).join(", ")} &bull;{" "}
                      {s.start_local_hhmm}–{s.end_local_hhmm} ({s.late_grace_minutes}m grace)
                    </div>
                  </li>
                ))}
              </ul>
            )}

            {canWrite && (
              <form onSubmit={handleAddSchedule} style={{ marginTop: "1rem" }}>
                <h3>Add Caregiver Window</h3>
                <label htmlFor="sched-label" style={{ display: "block" }}>
                  <span className="muted">Schedule Label</span>
                  <input
                    id="sched-label"
                    type="text"
                    className="field-input"
                    value={sLabel}
                    onChange={(e) => setSLabel(e.target.value)}
                    required
                  />
                </label>

                <div style={{ marginTop: "0.6rem" }}>
                  <span className="muted">Days of Week</span>
                  <div className="weekday-row" role="group" aria-label="Days of week">
                    {WEEKDAYS.map((w) => (
                      <button
                        key={w.idx}
                        type="button"
                        className={`weekday-btn ${sDays.includes(w.idx) ? "weekday-btn-active" : ""}`}
                        onClick={() => toggleWeekday(w.idx)}
                        aria-pressed={sDays.includes(w.idx)}
                      >
                        {w.label}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="actions-grid three-col">
                  <label htmlFor="sched-start">
                    <span className="muted">Start (HH:MM)</span>
                    <input
                      id="sched-start"
                      type="time"
                      className="field-input"
                      value={sStart}
                      onChange={(e) => setSStart(e.target.value)}
                    />
                  </label>
                  <label htmlFor="sched-end">
                    <span className="muted">End (HH:MM)</span>
                    <input
                      id="sched-end"
                      type="time"
                      className="field-input"
                      value={sEnd}
                      onChange={(e) => setSEnd(e.target.value)}
                    />
                  </label>
                  <label htmlFor="sched-grace">
                    <span className="muted">Grace (min)</span>
                    <input
                      id="sched-grace"
                      type="number"
                      min={5}
                      max={120}
                      className="field-input"
                      value={sGrace}
                      onChange={(e) => setSGrace(e.target.value)}
                    />
                  </label>
                </div>

                <div className="actions-grid">
                  <button id="add-schedule-submit" type="submit" className="btn btn-primary btn-sm">
                    Save Caregiver Schedule
                  </button>
                </div>
              </form>
            )}
          </div>
        </div>

        {/* Scoped Family Passkeys */}
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Family &amp; Viewer Passkeys (Zero Home ID Needed)</h2>
          <p className="muted">
            Create scoped passkeys restricted strictly to <strong>{activeHome?.display_name}</strong>{" "}
            so family members can sign in with 1 click and never need the platform Admin Key.
          </p>

          {mintedToken && (
            <div className="banner banner-ok" role="region" aria-label="Newly created passkey">
              <div>
                <strong>New Passkey (copy now &mdash; only SHA-256 hash is stored):</strong>
                <div style={{ marginTop: "0.35rem" }}>
                  <code className="code-chip">{mintedToken}</code>
                </div>
              </div>
              {shareUrl && (
                <div style={{ marginTop: "0.65rem" }}>
                  <strong>1-Click Sign-In Link (token stays in browser URL hash):</strong>
                  <div style={{ marginTop: "0.35rem" }}>
                    <code className="code-chip">{shareUrl}</code>
                  </div>
                </div>
              )}
            </div>
          )}

          {canWrite && (
            <form onSubmit={handleCreatePasskey}>
              <div className="actions-grid two-col">
                <label htmlFor="token-label">
                  <span className="muted">Device / Member Label</span>
                  <input
                    id="token-label"
                    type="text"
                    className="field-input"
                    value={tLabel}
                    onChange={(e) => setTLabel(e.target.value)}
                    required
                  />
                </label>
                <label htmlFor="token-role">
                  <span className="muted">Access Role</span>
                  <select
                    id="token-role"
                    className="field-input"
                    value={tRole}
                    onChange={(e) => setTRole(e.target.value as "family_admin" | "family_viewer")}
                  >
                    <option value="family_admin">Family Admin (full home controls &amp; ack)</option>
                    <option value="family_viewer">Family Viewer (read-only status)</option>
                  </select>
                </label>
              </div>
              <div className="inline-actions" style={{ marginTop: "0.75rem" }}>
                <button id="mint-passkey-btn" type="submit" className="btn btn-primary btn-sm">
                  Create 90-Day Passkey
                </button>
              </div>
            </form>
          )}

          {tokens.length > 0 && (
            <ul className="clean-list" style={{ marginTop: "1rem" }}>
              {tokens.map((t) => (
                <li key={t.token_id}>
                  <div className="card-header-row" style={{ marginBottom: 0 }}>
                    <span>
                      <strong>{t.label}</strong> (<code className="code-chip">{t.token_prefix}...</code>{" "}
                      &bull; {t.role})
                      {t.revoked_at_ms ? (
                        <span className="status-badge status-danger" style={{ marginLeft: 8 }}>
                          Revoked
                        </span>
                      ) : null}
                    </span>
                    {canWrite && !t.revoked_at_ms && (
                      <button
                        type="button"
                        className="btn btn-danger btn-sm"
                        onClick={() =>
                          activeHomeId &&
                          revokeHomeToken(activeHomeId, t.token_id, accessToken).then(loadAll)
                        }
                      >
                        Revoke
                      </button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      </section>
    </AuthenticatedPageGate>
  );
}
