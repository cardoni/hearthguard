"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { useAuth } from "@/context/AuthContext";
import {
  type AuthorizedUserItem,
  type CaregiverScheduleItem,
  type ContactItem,
  type HomePreferences,
  type HomeTokenItem,
  createHomeToken,
  deleteCaregiverSchedule,
  deleteHomeContact,
  deleteHomeUser,
  fetchHomeContacts,
  fetchHomePreferences,
  fetchHomeSchedules,
  fetchHomeTokens,
  fetchHomeUsers,
  revokeHomeToken,
  updateHomePreferences,
  upsertCaregiverSchedule,
  upsertHomeContact,
  upsertHomeUser,
} from "@/lib/api";
import { formatClock24To12, formatRoleLabel } from "@/lib/humanize";

const WEEKDAYS = [
  { idx: 0, label: "Mon" },
  { idx: 1, label: "Tue" },
  { idx: 2, label: "Wed" },
  { idx: 3, label: "Thu" },
  { idx: 4, label: "Fri" },
  { idx: 5, label: "Sat" },
  { idx: 6, label: "Sun" },
];

type CareTab = "rules" | "contacts" | "visits" | "family";

function ToggleRow({
  id,
  title,
  description,
  checked,
  disabled,
  onToggle,
}: {
  id: string;
  title: string;
  description: string;
  checked: boolean;
  disabled: boolean;
  onToggle: () => void;
}) {
  return (
    <div className="pref-row">
      <div>
        <div style={{ fontWeight: 600 }}>{title}</div>
        <div className="small-dim">{description}</div>
      </div>
      <button
        id={id}
        type="button"
        role="switch"
        aria-checked={checked}
        aria-label={title}
        disabled={disabled}
        className={`toggle-switch ${checked ? "toggle-switch-on" : ""}`}
        onClick={onToggle}
      >
        <span className="toggle-thumb" />
      </button>
    </div>
  );
}

export function CareAndAccessClient() {
  const { activeHomeId, activeHome, accessToken, principal } = useAuth();
  const [tab, setTab] = useState<CareTab>("rules");
  const [prefs, setPrefs] = useState<HomePreferences | null>(null);
  const [savingPrefs, setSavingPrefs] = useState(false);

  const [contacts, setContacts] = useState<ContactItem[]>([]);
  const [schedules, setSchedules] = useState<CaregiverScheduleItem[]>([]);
  const [tokens, setTokens] = useState<HomeTokenItem[]>([]);
  const [authorizedUsers, setAuthorizedUsers] = useState<AuthorizedUserItem[]>([]);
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

  // Authorized Google/Apple email form
  const [uName, setUName] = useState("");
  const [uEmail, setUEmail] = useState("");
  const [uRole, setURole] = useState<"family_admin" | "family_viewer">("family_admin");

  // Family passkey form
  const [tLabel, setTLabel] = useState("Family Member Phone");
  const [tRole, setTRole] = useState<"family_admin" | "family_viewer">("family_admin");
  const [mintedToken, setMintedToken] = useState<string | null>(null);

  const canWrite = Boolean(principal?.can_write);

  useEffect(() => {
    if (typeof window === "undefined") return;
    const param = new URLSearchParams(window.location.search).get("tab");
    if (param === "rules" || param === "contacts" || param === "visits" || param === "family") {
      setTab(param);
    }
  }, []);

  const loadAll = useCallback(async () => {
    if (!activeHomeId || !accessToken) return;
    try {
      const [pData, cList, sList, tList, uList] = await Promise.all([
        fetchHomePreferences(activeHomeId, accessToken).catch(() => null),
        fetchHomeContacts(activeHomeId, accessToken),
        fetchHomeSchedules(activeHomeId, accessToken),
        fetchHomeTokens(activeHomeId, accessToken),
        fetchHomeUsers(activeHomeId, accessToken).catch(() => []),
      ]);
      if (pData) setPrefs(pData);
      setContacts(cList);
      setSchedules(sList);
      setTokens(tList);
      setAuthorizedUsers(uList);
      setError(null);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to load settings.");
    }
  }, [activeHomeId, accessToken]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  async function handleSavePrefs(patch?: Partial<HomePreferences>) {
    if (!activeHomeId || !accessToken || !prefs) return;
    const next = patch ? { ...prefs, ...patch } : prefs;
    setPrefs(next);
    setSavingPrefs(true);
    setError(null);
    try {
      const saved = await updateHomePreferences(
        activeHomeId,
        {
          morning_deadline_local: next.morning_deadline_local,
          max_quiet_hours: next.max_quiet_hours,
          bathroom_max_minutes: next.bathroom_max_minutes,
          night_window_start_local: next.night_window_start_local,
          night_window_end_local: next.night_window_end_local,
          night_out_of_bed_max_minutes: next.night_out_of_bed_max_minutes,
          night_restlessness_threshold: next.night_restlessness_threshold,
          daily_digest_local: next.daily_digest_local,
          morning_deadline_enabled: next.morning_deadline_enabled,
          max_quiet_hours_enabled: next.max_quiet_hours_enabled,
          bathroom_dwell_enabled: next.bathroom_dwell_enabled,
          night_out_of_bed_enabled: next.night_out_of_bed_enabled,
          night_door_alert_enabled: next.night_door_alert_enabled,
          night_restlessness_enabled: next.night_restlessness_enabled,
          caregiver_schedule_alerts_enabled: next.caregiver_schedule_alerts_enabled,
          daily_digest_enabled: next.daily_digest_enabled,
          mobility_tracking_enabled: next.mobility_tracking_enabled,
          scene_hazards_enabled: next.scene_hazards_enabled,
          vlm_ask_enabled: next.vlm_ask_enabled,
          incident_retention_days: next.incident_retention_days,
        },
        accessToken
      );
      setPrefs(saved);
      setNotice("Saved alert & daily summary preferences.");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to save preferences.");
    } finally {
      setSavingPrefs(false);
    }
  }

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
      setNotice("Saved family contact.");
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

  async function handleAddAuthorizedUser(e: FormEvent) {
    e.preventDefault();
    if (!activeHomeId || !accessToken || !uEmail.trim() || !uName.trim()) return;
    try {
      const saved = await upsertHomeUser(
        activeHomeId,
        {
          email: uEmail.trim(),
          display_name: uName.trim(),
          role: uRole,
          enabled: true,
        },
        accessToken
      );
      setUName("");
      setUEmail("");
      setNotice(
        `Authorized ${saved.email} to sign in with Google or Apple for ${activeHome?.display_name ?? "this home"}.`
      );
      await loadAll();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to authorize family email.");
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
      setNotice(`Created invite link for "${created.label}". Copy it below (shown once).`);
      await loadAll();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to create invite.");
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
      pageTitle="Care, Alert Rules & Family Access"
      pageDescription="Choose what is worth interrupting you, set up your family call list, and manage private caregiver visit schedules."
    >
      <section aria-labelledby="care-heading">
        <div className="page-header">
          <div>
            <span className="page-eyebrow">Alerts That Matter</span>
            <h1 id="care-heading">Care, Rules &amp; Family Access</h1>
            <p className="page-subtitle">
              Tailoring <strong>{activeHome?.display_name}</strong> &mdash; Ordinary days stay
              quiet; real exceptions reach the right person immediately.
            </p>
          </div>
        </div>

        <div className="segmented-tabs" role="tablist" aria-label="Care & settings sections">
          {(
            [
              { id: "rules", label: "Alert Preferences" },
              { id: "contacts", label: `Family Call List (${contacts.length})` },
              { id: "visits", label: `Caregiver Schedules (${schedules.length})` },
              { id: "family", label: `Family Access (${authorizedUsers.length + tokens.length})` },
            ] as const
          ).map((item) => (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={tab === item.id}
              className={`segmented-tab ${tab === item.id ? "segmented-tab-active" : ""}`}
              onClick={() => setTab(item.id)}
            >
              {item.label}
            </button>
          ))}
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

        {/* TAB 1: Alert Preferences ("What's worth interrupting me?") */}
        {tab === "rules" && prefs && (
          <div className="two-col-layout">
            <div className="card">
              <h2 style={{ marginTop: 0 }}>What&apos;s worth interrupting you?</h2>
              <p className="small-dim" style={{ marginTop: 0 }}>
                Fall and floor safety alerts are always active and bypass quiet hours. Toggle
                routine and overnight check-ins below.
              </p>

              <ToggleRow
                id="pref-night-door"
                title="Unexpected nighttime front door"
                description={`Immediate urgent alert if an entry door is crossed between ${formatClock24To12(prefs.night_window_start_local)} and ${formatClock24To12(prefs.night_window_end_local)}.`}
                checked={prefs.night_door_alert_enabled}
                disabled={!canWrite || savingPrefs}
                onToggle={() =>
                  void handleSavePrefs({ night_door_alert_enabled: !prefs.night_door_alert_enabled })
                }
              />
              <ToggleRow
                id="pref-night-restless"
                title="Unusual nighttime restlessness"
                description={`Ordinary trips wait for morning; notify sooner after ${prefs.night_restlessness_threshold}+ separate trips overnight.`}
                checked={prefs.night_restlessness_enabled}
                disabled={!canWrite || savingPrefs}
                onToggle={() =>
                  void handleSavePrefs({
                    night_restlessness_enabled: !prefs.night_restlessness_enabled,
                  })
                }
              />
              <ToggleRow
                id="pref-night-bed"
                title="Extended time out of bed at night"
                description={`Urgent alert if up for ${prefs.night_out_of_bed_max_minutes}+ min without returning to bed.`}
                checked={prefs.night_out_of_bed_enabled}
                disabled={!canWrite || savingPrefs}
                onToggle={() =>
                  void handleSavePrefs({ night_out_of_bed_enabled: !prefs.night_out_of_bed_enabled })
                }
              />
              <ToggleRow
                id="pref-bathroom"
                title="Extended solo bathroom time"
                description={`Urgent alert after ${prefs.bathroom_max_minutes} min solo in bathroom doorway zone.`}
                checked={prefs.bathroom_dwell_enabled}
                disabled={!canWrite || savingPrefs}
                onToggle={() =>
                  void handleSavePrefs({ bathroom_dwell_enabled: !prefs.bathroom_dwell_enabled })
                }
              />
              <ToggleRow
                id="pref-morning"
                title="Morning routine check-in"
                description={`Gentle nudge if no morning movement is seen by ${formatClock24To12(prefs.morning_deadline_local)}.`}
                checked={prefs.morning_deadline_enabled}
                disabled={!canWrite || savingPrefs}
                onToggle={() =>
                  void handleSavePrefs({ morning_deadline_enabled: !prefs.morning_deadline_enabled })
                }
              />
              <ToggleRow
                id="pref-quiet"
                title="Unusual daytime quiet"
                description={`Check-in after ${prefs.max_quiet_hours} quiet hours during waking hours (paused when Away).`}
                checked={prefs.max_quiet_hours_enabled}
                disabled={!canWrite || savingPrefs}
                onToggle={() =>
                  void handleSavePrefs({ max_quiet_hours_enabled: !prefs.max_quiet_hours_enabled })
                }
              />
              <ToggleRow
                id="pref-caregiver"
                title="Caregiver late, short, or missed alerts"
                description="Private arrival checks against your weekly caregiver windows (no facial recognition)."
                checked={prefs.caregiver_schedule_alerts_enabled}
                disabled={!canWrite || savingPrefs}
                onToggle={() =>
                  void handleSavePrefs({
                    caregiver_schedule_alerts_enabled: !prefs.caregiver_schedule_alerts_enabled,
                  })
                }
              />
              <ToggleRow
                id="pref-digest"
                title="Evening reassurance summary"
                description={`Send one plain-language summary at ${formatClock24To12(prefs.daily_digest_local)} each evening.`}
                checked={prefs.daily_digest_enabled}
                disabled={!canWrite || savingPrefs}
                onToggle={() =>
                  void handleSavePrefs({ daily_digest_enabled: !prefs.daily_digest_enabled })
                }
              />
              <ToggleRow
                id="pref-mobility"
                title="Gentle walking pace & mobility trends (no facial recognition)"
                description="Notice gradual changes in walking pace, getting up from chairs, and steadying moments for Trends & Doctor's Summary."
                checked={prefs.mobility_tracking_enabled}
                disabled={!canWrite || savingPrefs}
                onToggle={() =>
                  void handleSavePrefs({
                    mobility_tracking_enabled: !prefs.mobility_tracking_enabled,
                  })
                }
              />
              <ToggleRow
                id="pref-scene-hazards"
                title="Opt-in trip-hazard & kitchen checks (face-blurred)"
                description="Off by default so no video ever leaves HearthGuard. Optional face-blurred room checks when you turn this on."
                checked={prefs.scene_hazards_enabled}
                disabled={!canWrite || savingPrefs}
                onToggle={() =>
                  void handleSavePrefs({ scene_hazards_enabled: !prefs.scene_hazards_enabled })
                }
              />
            </div>

            <div className="card">
              <h2 style={{ marginTop: 0 }}>Timing, Thresholds &amp; Retention</h2>
              <p className="small-dim" style={{ marginTop: 0 }}>
                Adjust these windows to match your loved one&apos;s natural daily rhythm.
              </p>

              <div className="actions-grid two-col" style={{ marginTop: 0 }}>
                <label htmlFor="pref-digest-time">
                  <span className="muted">Evening Summary Hour</span>
                  <input
                    id="pref-digest-time"
                    type="time"
                    className="field-input"
                    value={prefs.daily_digest_local}
                    disabled={!canWrite}
                    onChange={(e) => setPrefs({ ...prefs, daily_digest_local: e.target.value })}
                  />
                </label>
                <label htmlFor="pref-morning-deadline">
                  <span className="muted">Morning Check-In By</span>
                  <input
                    id="pref-morning-deadline"
                    type="time"
                    className="field-input"
                    value={prefs.morning_deadline_local}
                    disabled={!canWrite}
                    onChange={(e) => setPrefs({ ...prefs, morning_deadline_local: e.target.value })}
                  />
                </label>
                <label htmlFor="pref-night-start">
                  <span className="muted">Night Window Starts</span>
                  <input
                    id="pref-night-start"
                    type="time"
                    className="field-input"
                    value={prefs.night_window_start_local}
                    disabled={!canWrite}
                    onChange={(e) =>
                      setPrefs({ ...prefs, night_window_start_local: e.target.value })
                    }
                  />
                </label>
                <label htmlFor="pref-night-end">
                  <span className="muted">Night Window Ends</span>
                  <input
                    id="pref-night-end"
                    type="time"
                    className="field-input"
                    value={prefs.night_window_end_local}
                    disabled={!canWrite}
                    onChange={(e) => setPrefs({ ...prefs, night_window_end_local: e.target.value })}
                  />
                </label>
                <label htmlFor="pref-restless-trips">
                  <span className="muted">Restless Night Trips Alert</span>
                  <input
                    id="pref-restless-trips"
                    type="number"
                    min={2}
                    max={15}
                    className="field-input"
                    value={prefs.night_restlessness_threshold}
                    disabled={!canWrite}
                    onChange={(e) =>
                      setPrefs({
                        ...prefs,
                        night_restlessness_threshold: Number.parseInt(e.target.value, 10) || 4,
                      })
                    }
                  />
                </label>
                <label htmlFor="pref-bathroom-min">
                  <span className="muted">Bathroom Check-In (min)</span>
                  <input
                    id="pref-bathroom-min"
                    type="number"
                    min={10}
                    max={120}
                    className="field-input"
                    value={prefs.bathroom_max_minutes}
                    disabled={!canWrite}
                    onChange={(e) =>
                      setPrefs({
                        ...prefs,
                        bathroom_max_minutes: Number.parseFloat(e.target.value) || 40,
                      })
                    }
                  />
                </label>
                <label htmlFor="pref-quiet-hours">
                  <span className="muted">Daytime Quiet Alert (hrs)</span>
                  <input
                    id="pref-quiet-hours"
                    type="number"
                    min={1}
                    max={16}
                    step={0.5}
                    className="field-input"
                    value={prefs.max_quiet_hours}
                    disabled={!canWrite}
                    onChange={(e) =>
                      setPrefs({
                        ...prefs,
                        max_quiet_hours: Number.parseFloat(e.target.value) || 5,
                      })
                    }
                  />
                </label>
                <label htmlFor="pref-retention-days">
                  <span className="muted">Incident Frame Retention (days)</span>
                  <input
                    id="pref-retention-days"
                    type="number"
                    min={7}
                    max={90}
                    className="field-input"
                    value={prefs.incident_retention_days}
                    disabled={!canWrite}
                    onChange={(e) =>
                      setPrefs({
                        ...prefs,
                        incident_retention_days: Number.parseInt(e.target.value, 10) || 30,
                      })
                    }
                  />
                </label>
              </div>

              {canWrite && (
                <div className="inline-actions" style={{ marginTop: "1.1rem" }}>
                  <button
                    type="button"
                    id="save-prefs-btn"
                    className="btn btn-primary btn-pill"
                    disabled={savingPrefs}
                    onClick={() => void handleSavePrefs()}
                  >
                    {savingPrefs ? "Saving..." : "Save Timing Preferences"}
                  </button>
                </div>
              )}
            </div>
          </div>
        )}

        {/* TAB 2: Family Call List */}
        {tab === "contacts" && (
          <div className="two-col-layout">
            <div className="card">
              <h2 style={{ marginTop: 0 }}>Family Call List ({contacts.length})</h2>
              <p className="small-dim" style={{ marginTop: 0 }}>
                For possible falls or someone unable to get up, HearthGuard alerts contacts in
                priority order via push, text, and voice phone call (bypassing quiet hours) until
                someone confirms they&apos;ve got it.
              </p>
              {contacts.length === 0 ? (
                <p className="muted">No family contacts added yet.</p>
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
                            className="btn btn-secondary btn-sm btn-pill"
                            onClick={() =>
                              activeHomeId &&
                              deleteHomeContact(activeHomeId, c.contact_id, accessToken).then(
                                loadAll
                              )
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
            </div>

            {canWrite && (
              <div className="card">
                <h2 style={{ marginTop: 0 }}>Add Family Contact</h2>
                <form onSubmit={handleAddContact}>
                  <div className="actions-grid two-col" style={{ marginTop: 0 }}>
                    <label htmlFor="contact-name">
                      <span className="muted">Name or Role</span>
                      <input
                        id="contact-name"
                        type="text"
                        className="field-input"
                        value={cName}
                        onChange={(e) => setCName(e.target.value)}
                        placeholder="Primary Contact"
                        required
                      />
                    </label>
                    <label htmlFor="contact-phone">
                      <span className="muted">Mobile Phone (E.164)</span>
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
                  <div className="actions-grid two-col" style={{ marginTop: "0.7rem" }}>
                    <label htmlFor="contact-priority">
                      <span className="muted">Call Order (1 = First)</span>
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
                    <div
                      style={{
                        display: "flex",
                        alignItems: "flex-end",
                        gap: "1.1rem",
                        paddingBottom: "0.55rem",
                      }}
                    >
                      <label className="inline-actions">
                        <input
                          type="checkbox"
                          checked={cSms}
                          onChange={(e) => setCSms(e.target.checked)}
                          style={{ width: 18, height: 18, accentColor: "var(--brand-terracotta)" }}
                        />
                        <span>SMS Text</span>
                      </label>
                      <label className="inline-actions">
                        <input
                          type="checkbox"
                          checked={cVoice}
                          onChange={(e) => setCVoice(e.target.checked)}
                          style={{ width: 18, height: 18, accentColor: "var(--brand-terracotta)" }}
                        />
                        <span>Voice Call</span>
                      </label>
                    </div>
                  </div>
                  <div className="inline-actions" style={{ marginTop: "1rem" }}>
                    <button
                      id="add-contact-submit"
                      type="submit"
                      className="btn btn-primary btn-pill"
                    >
                      Save Contact
                    </button>
                  </div>
                </form>
              </div>
            )}
          </div>
        )}

        {/* TAB 3: Caregiver Schedules */}
        {tab === "visits" && (
          <div className="two-col-layout">
            <div className="card">
              <h2 style={{ marginTop: 0 }}>Expected Caregiver Windows ({schedules.length})</h2>
              <p className="small-dim" style={{ marginTop: 0 }}>
                Private arrival checks notify your family if an expected caregiver hasn&apos;t
                arrived within the grace window or leaves early.
              </p>
              {schedules.length === 0 ? (
                <p className="muted">No caregiver schedules configured yet.</p>
              ) : (
                <ul className="clean-list">
                  {schedules.map((s) => (
                    <li key={s.schedule_id}>
                      <div className="card-header-row" style={{ marginBottom: "0.2rem" }}>
                        <strong>{s.label}</strong>
                        {canWrite && (
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm btn-pill"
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
                        {formatClock24To12(s.start_local_hhmm)} &ndash;{" "}
                        {formatClock24To12(s.end_local_hhmm)} ({s.late_grace_minutes} min grace)
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            {canWrite && (
              <div className="card">
                <h2 style={{ marginTop: 0 }}>Add Caregiver Window</h2>
                <form onSubmit={handleAddSchedule}>
                  <label htmlFor="sched-label" style={{ display: "block" }}>
                    <span className="muted">Visit Label</span>
                    <input
                      id="sched-label"
                      type="text"
                      className="field-input"
                      value={sLabel}
                      onChange={(e) => setSLabel(e.target.value)}
                      required
                    />
                  </label>

                  <div style={{ marginTop: "0.75rem" }}>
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
                      <span className="muted">Start</span>
                      <input
                        id="sched-start"
                        type="time"
                        className="field-input"
                        value={sStart}
                        onChange={(e) => setSStart(e.target.value)}
                      />
                    </label>
                    <label htmlFor="sched-end">
                      <span className="muted">End</span>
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

                  <div className="inline-actions" style={{ marginTop: "1rem" }}>
                    <button
                      id="add-schedule-submit"
                      type="submit"
                      className="btn btn-primary btn-pill"
                    >
                      Save Caregiver Schedule
                    </button>
                  </div>
                </form>
              </div>
            )}
          </div>
        )}

        {/* TAB 4: Family Access (Google/Apple Sign-In Emails + Family Passkeys) */}
        {tab === "family" && (
          <div style={{ display: "flex", flexDirection: "column", gap: "1.25rem" }}>
            <div className="card">
              <h2 style={{ marginTop: 0 }}>Google &amp; Apple Sign-In Accounts</h2>
              <p className="muted" style={{ marginTop: 0 }}>
                Add family members&apos; email addresses below so they can sign in to{" "}
                <strong>{activeHome?.display_name}</strong> with their Google or Apple account.
                Public self-signup is closed &mdash; only emails listed here (or owner admins) are
                allowed in.
              </p>

              {canWrite && (
                <form onSubmit={handleAddAuthorizedUser}>
                  <div className="actions-grid three-col" style={{ marginTop: 0 }}>
                    <label htmlFor="oauth-user-name">
                      <span className="muted">Family Member Name</span>
                      <input
                        id="oauth-user-name"
                        type="text"
                        className="field-input"
                        value={uName}
                        onChange={(e) => setUName(e.target.value)}
                        placeholder="e.g. Alex"
                        required
                      />
                    </label>
                    <label htmlFor="oauth-user-email">
                      <span className="muted">Google or Apple Email</span>
                      <input
                        id="oauth-user-email"
                        type="email"
                        className="field-input"
                        value={uEmail}
                        onChange={(e) => setUEmail(e.target.value)}
                        placeholder="alex@example.com"
                        required
                      />
                    </label>
                    <label htmlFor="oauth-user-role">
                      <span className="muted">Permission Level</span>
                      <select
                        id="oauth-user-role"
                        className="field-input"
                        value={uRole}
                        onChange={(e) =>
                          setURole(e.target.value as "family_admin" | "family_viewer")
                        }
                      >
                        <option value="family_admin">Family Admin (full controls &amp; alerts)</option>
                        <option value="family_viewer">Family Member (read-only reassurance)</option>
                      </select>
                    </label>
                  </div>
                  <div className="inline-actions" style={{ marginTop: "0.9rem" }}>
                    <button
                      id="add-oauth-user-btn"
                      type="submit"
                      className="btn btn-primary btn-pill"
                    >
                      Authorize Email for Sign-In
                    </button>
                  </div>
                </form>
              )}

              {authorizedUsers.length === 0 ? (
                <p className="small-dim" style={{ marginTop: "1rem", marginBottom: 0 }}>
                  No home-specific sign-in emails added yet. Add a family member&apos;s Google or
                  Apple email above.
                </p>
              ) : (
                <ul className="clean-list" style={{ marginTop: "1.15rem" }}>
                  {authorizedUsers.map((u) => (
                    <li key={u.user_id}>
                      <div className="card-header-row" style={{ marginBottom: "0.2rem" }}>
                        <span>
                          <strong>{u.display_name}</strong>{" "}
                          <code className="code-chip">{u.email}</code>{" "}
                          <span className="small-dim">&middot; {formatRoleLabel(u.role)}</span>
                        </span>
                        {canWrite && (
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm btn-pill"
                            onClick={() =>
                              activeHomeId &&
                              deleteHomeUser(activeHomeId, u.user_id, accessToken).then(loadAll)
                            }
                          >
                            Remove
                          </button>
                        )}
                      </div>
                      <div className="small-dim">
                        Linked:{" "}
                        {[
                          u.google_linked ? "Google" : null,
                          u.apple_linked ? "Apple" : null,
                        ]
                          .filter(Boolean)
                          .join(" & ") || "Waiting for first sign-in"}
                        {u.last_login_at_ms
                          ? ` • Last signed in ${new Date(u.last_login_at_ms).toLocaleDateString()}`
                          : ""}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="card">
              <h2 style={{ marginTop: 0 }}>Family Passkeys &amp; 1-Click Invite Links</h2>
              <p className="muted" style={{ marginTop: 0 }}>
                Need a quick device passkey for a relative or trusted caregiver without using Google
                or Apple? Create a scoped passkey for <strong>{activeHome?.display_name}</strong>{" "}
                that can be revoked anytime.
              </p>

              {mintedToken && (
                <div className="banner banner-ok" role="region" aria-label="Newly created invite">
                  <div>
                    <strong>1-Click Family Sign-In Link (copy now &mdash; shown once):</strong>
                    <div style={{ marginTop: "0.4rem" }}>
                      <code className="code-chip">{shareUrl || mintedToken}</code>
                    </div>
                  </div>
                  {shareUrl && (
                    <div className="inline-actions" style={{ marginTop: "0.65rem" }}>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm btn-pill"
                        onClick={() => {
                          void navigator.clipboard?.writeText(shareUrl);
                          setNotice("Copied 1-click family invite link to clipboard.");
                        }}
                      >
                        Copy Invite Link
                      </button>
                    </div>
                  )}
                </div>
              )}

              {canWrite && (
                <form onSubmit={handleCreatePasskey}>
                  <div className="actions-grid two-col" style={{ marginTop: 0 }}>
                    <label htmlFor="token-label">
                      <span className="muted">Family Member or Device Label</span>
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
                      <span className="muted">Permission Level</span>
                      <select
                        id="token-role"
                        className="field-input"
                        value={tRole}
                        onChange={(e) =>
                          setTRole(e.target.value as "family_admin" | "family_viewer")
                        }
                      >
                        <option value="family_admin">Family Admin (full controls &amp; alerts)</option>
                        <option value="family_viewer">Family Member (read-only reassurance)</option>
                      </select>
                    </label>
                  </div>
                  <div className="inline-actions" style={{ marginTop: "0.9rem" }}>
                    <button
                      id="mint-passkey-btn"
                      type="submit"
                      className="btn btn-primary btn-pill"
                    >
                      Create 90-Day Family Passkey
                    </button>
                  </div>
                </form>
              )}

              {tokens.length > 0 && (
                <ul className="clean-list" style={{ marginTop: "1.25rem" }}>
                  {tokens.map((t) => (
                    <li key={t.token_id}>
                      <div className="card-header-row" style={{ marginBottom: 0 }}>
                        <span>
                          <strong>{t.label}</strong> &middot; {formatRoleLabel(t.role)}{" "}
                          <code className="code-chip">{t.token_prefix}...</code>
                          {t.revoked_at_ms ? (
                            <span className="status-badge status-danger" style={{ marginLeft: 8 }}>
                              Revoked
                            </span>
                          ) : null}
                        </span>
                        {canWrite && !t.revoked_at_ms && (
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm btn-pill"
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
          </div>
        )}
      </section>
    </AuthenticatedPageGate>
  );
}
