"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { type FormEvent, useCallback, useEffect, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { useAuth } from "@/context/AuthContext";
import {
  type ActivityAlertSummary,
  type CameraSummary,
  type CaregiverVisitSummary,
  type DailyDigestSummary,
  type HomeLiveIngestionView,
  type HomePreferences,
  type HomeStateSummary,
  type HomeTimelineView,
  type IncidentListItem,
  fetchHomeDashboard,
  fetchHomeDigests,
  fetchHomePreferences,
  fetchHomeTimeline,
  generateHomeDigestNow,
  probeHomeCameraNow,
  runHomeSimulation,
  setHomeAwayOverride,
  startHomeRingOAuth,
  syncHomeRingDevices,
  updateHomeSettings,
} from "@/lib/api";
import {
  formatCameraStateLabel,
  formatClock24To12,
  formatDateLong,
  formatDownTierLabel,
  formatOccupancyLabel,
  formatRelativeTime,
  formatRuleTypeLabel,
  formatVisitStatusLabel,
} from "@/lib/humanize";

function badgeClassForState(state: string): string {
  if (state === "INCIDENT" || state === "DOWN_SUSPECTED" || state === "OPEN") {
    return "status-badge status-danger";
  }
  if (state === "ACTIVE" || state === "HOME_OCCUPIED" || state === "ONLINE" || state === "online") {
    return "status-badge status-ok";
  }
  if (state === "WATCH" || state === "AWAY" || state === "VISIT_ACTIVE") {
    return "status-badge status-warn";
  }
  return "status-badge";
}

function localDateKey(timeZone: string): string {
  try {
    return new Intl.DateTimeFormat("en-CA", {
      timeZone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(new Date());
  } catch {
    return new Intl.DateTimeFormat("en-CA", {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(new Date());
  }
}

export function FamilyDashboardClient() {
  const router = useRouter();
  const { activeHomeId, activeHome, accessToken, principal, refreshSession } = useAuth();
  const [loading, setLoading] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [state, setState] = useState<HomeStateSummary | null>(null);
  const [cameras, setCameras] = useState<CameraSummary[]>([]);
  const [visits, setVisits] = useState<CaregiverVisitSummary[]>([]);
  const [alerts, setAlerts] = useState<ActivityAlertSummary[]>([]);
  const [incidents, setIncidents] = useState<IncidentListItem[]>([]);
  const [digests, setDigests] = useState<DailyDigestSummary[]>([]);
  const [ingestion, setIngestion] = useState<HomeLiveIngestionView | null>(null);
  const [timeline, setTimeline] = useState<HomeTimelineView | null>(null);
  const [prefs, setPrefs] = useState<HomePreferences | null>(null);

  const [historyDate, setHistoryDate] = useState<string | null>(null);
  const [showRawDigest, setShowRawDigest] = useState(false);
  const [quickQuestion, setQuickQuestion] = useState("");
  const [editingHome, setEditingHome] = useState(false);
  const [editName, setEditName] = useState("");
  const [editTz, setEditTz] = useState("America/Los_Angeles");

  const canWrite = Boolean(principal?.can_write);

  const loadDashboard = useCallback(async () => {
    if (!activeHomeId || !accessToken) return;
    setLoading(true);
    setError(null);
    try {
      const [data, tl, pr] = await Promise.all([
        fetchHomeDashboard(activeHomeId, accessToken),
        fetchHomeTimeline(activeHomeId, accessToken).catch(() => null),
        fetchHomePreferences(activeHomeId, accessToken).catch(() => null),
      ]);
      setState(data.state);
      setCameras(data.cameras);
      setVisits(data.visits);
      setAlerts(data.alerts);
      setIncidents(data.incidents);
      setDigests(data.digests);
      setIngestion(data.ingestion);
      setTimeline(tl);
      setPrefs(pr);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to load today's view.");
    } finally {
      setLoading(false);
    }
  }, [activeHomeId, accessToken]);

  useEffect(() => {
    void loadDashboard();
  }, [loadDashboard]);

  useEffect(() => {
    setHistoryDate(null);
  }, [activeHomeId]);

  const refreshDigests = useCallback(async () => {
    if (!activeHomeId || !accessToken) return;
    try {
      const [nextDigests, nextTl] = await Promise.all([
        fetchHomeDigests(activeHomeId, accessToken),
        fetchHomeTimeline(activeHomeId, accessToken).catch(() => null),
      ]);
      setDigests(nextDigests);
      if (nextTl) setTimeline(nextTl);
    } catch {
      // Keep current reassurance data on screen during background refresh
    }
  }, [activeHomeId, accessToken]);

  useEffect(() => {
    if (!activeHomeId || !accessToken) return;
    const timer = window.setInterval(() => {
      void refreshDigests();
    }, 60_000);
    return () => window.clearInterval(timer);
  }, [refreshDigests, activeHomeId, accessToken]);

  useEffect(() => {
    if (activeHome) {
      setEditName(activeHome.display_name);
      setEditTz(activeHome.timezone);
    }
  }, [activeHome]);

  async function handleToggleAway(hours: number | null) {
    if (!activeHomeId || !accessToken) return;
    setBusyAction("away");
    setError(null);
    try {
      const untilMs = hours !== null ? Date.now() + hours * 3_600_000 : null;
      const updated = await setHomeAwayOverride(activeHomeId, untilMs, accessToken);
      setState((prev) => ({
        home_id: updated.home_id,
        occupancy_state: updated.occupancy_state,
        last_known_room: prev?.last_known_room ?? null,
        last_human_activity_ms: prev?.last_human_activity_ms ?? null,
        manual_away_until_ms: updated.manual_away_until_ms,
      }));
      setNotice(
        hours !== null
          ? `Away / With Me mode active for ${hours} hours. Routine alerts paused.`
          : "Welcome back — home safety monitoring resumed."
      );
      await refreshSession();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to update Away mode.");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleSaveHomeSettings() {
    if (!activeHomeId || !accessToken || !editName.trim()) return;
    setBusyAction("save-home");
    setError(null);
    try {
      await updateHomeSettings(
        activeHomeId,
        { display_name: editName.trim(), timezone: editTz },
        accessToken
      );
      setEditingHome(false);
      setNotice("Updated home name and timezone.");
      await refreshSession();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to save home settings.");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleSyncRing() {
    if (!activeHomeId || !accessToken) return;
    setBusyAction("ring-sync");
    setError(null);
    try {
      const res = await syncHomeRingDevices(activeHomeId, accessToken);
      setNotice(`Synced ${res.camera_count} camera(s) from Ring.`);
      await Promise.all([loadDashboard(), refreshSession()]);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Ring camera sync failed.");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleStartRingOAuth() {
    if (!activeHomeId || !accessToken) return;
    setBusyAction("ring-oauth");
    setError(null);
    try {
      const res = await startHomeRingOAuth(activeHomeId, accessToken);
      window.location.href = res.authorize_url;
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to connect Ring.");
      setBusyAction(null);
    }
  }

  async function handleProbeCamera(cameraId: string) {
    if (!activeHomeId || !accessToken) return;
    setBusyAction(`probe:${cameraId}`);
    setError(null);
    try {
      const res = await probeHomeCameraNow(activeHomeId, cameraId, accessToken);
      setNotice(
        res.has_live_frame
          ? "Updated face-blurred room snapshot."
          : "Requested a fresh camera snapshot."
      );
      await loadDashboard();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Snapshot update failed.");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleQuickWalkThrough() {
    if (!activeHomeId || !accessToken) return;
    setBusyAction("walk-sim");
    setError(null);
    try {
      await runHomeSimulation(activeHomeId, { scenario: "walk_through" }, accessToken);
      setNotice("Walk-through test completed — your pipeline is responding normally.");
      await Promise.all([loadDashboard(), refreshSession()]);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Test check failed.");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleGenerateDigest() {
    if (!activeHomeId || !accessToken) return;
    setBusyAction("digest");
    setError(null);
    try {
      const created = await generateHomeDigestNow(activeHomeId, accessToken);
      setDigests((prev) => {
        const without = prev.filter((d) => d.local_date !== created.local_date);
        return [created, ...without].sort((a, b) => b.local_date.localeCompare(a.local_date));
      });
      setNotice("Refreshed today's reassurance summary.");
      await loadDashboard();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to update summary.");
    } finally {
      setBusyAction(null);
    }
  }

  function handleQuickAsk(e: FormEvent) {
    e.preventDefault();
    const q = quickQuestion.trim();
    if (!q) {
      router.push("/ask");
      return;
    }
    router.push(`/ask?q=${encodeURIComponent(q)}`);
  }

  const openIncidents = incidents.filter((i) => i.status === "OPEN");
  const tzName = activeHome?.timezone ?? "America/Los_Angeles";
  const todayLocal = localDateKey(tzName);
  const todayDigest = digests.find((d) => d.local_date === todayLocal) ?? null;
  const historyDigests = digests.filter((d) => d.local_date !== todayLocal);
  const selectedHistory = historyDigests.find((d) => d.local_date === historyDate) ?? null;
  const liveFramesByCam = new Map((ingestion?.live_frames ?? []).map((f) => [f.camera_id, f]));
  const ringLinked = (ingestion?.ring_accounts.length ?? 0) > 0;
  const digestHourLabel = formatClock24To12(prefs?.daily_digest_local ?? "20:00");
  const isAway = state?.occupancy_state === "AWAY";

  return (
    <AuthenticatedPageGate
      pageTitle="Today at Home"
      pageDescription="Calm daily reassurance, overnight story, room activity, and safety alerts."
    >
      <section aria-labelledby="dash-heading">
        {/* Top Greeting Header */}
        <div className="page-header">
          <div>
            <span className="page-eyebrow">{formatDateLong(todayLocal)}</span>
            <h1 id="dash-heading">{activeHome?.display_name ?? "Today at Home"}</h1>
            <p className="page-subtitle">
              {formatOccupancyLabel(state?.occupancy_state)}
              {state?.last_known_room ? ` · Last seen in ${state.last_known_room}` : ""}
              {state?.last_human_activity_ms
                ? ` (${formatRelativeTime(state.last_human_activity_ms)})`
                : ""}
            </p>
          </div>
          <div className="inline-actions">
            {canWrite && (
              <button
                type="button"
                id="dash-edit-home-btn"
                className="btn btn-secondary btn-sm btn-pill"
                onClick={() => setEditingHome((v) => !v)}
              >
                {editingHome ? "Done" : "Home Settings"}
              </button>
            )}
            <button
              type="button"
              id="dash-refresh-btn"
              className="btn btn-secondary btn-sm btn-pill"
              onClick={loadDashboard}
              disabled={loading}
            >
              {loading ? "Refreshing..." : "Refresh"}
            </button>
          </div>
        </div>

        {editingHome && canWrite && (
          <div className="card">
            <h2 style={{ marginTop: 0 }}>Home Name &amp; Timezone</h2>
            <div className="actions-grid two-col" style={{ marginTop: 0 }}>
              <label htmlFor="edit-home-name">
                <span className="muted">Friendly Home Name</span>
                <input
                  id="edit-home-name"
                  type="text"
                  className="field-input"
                  value={editName}
                  onChange={(e) => setEditName(e.target.value)}
                />
              </label>
              <label htmlFor="edit-home-tz">
                <span className="muted">Local Timezone</span>
                <input
                  id="edit-home-tz"
                  type="text"
                  className="field-input"
                  value={editTz}
                  onChange={(e) => setEditTz(e.target.value)}
                />
              </label>
            </div>
            <div className="inline-actions" style={{ marginTop: "0.9rem" }}>
              <button
                type="button"
                id="save-home-settings-btn"
                className="btn btn-primary btn-sm btn-pill"
                onClick={handleSaveHomeSettings}
                disabled={busyAction === "save-home"}
              >
                Save Changes
              </button>
            </div>
          </div>
        )}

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

        {/* Hero Status Card: Either Urgent Open Alert OR Calm Reassurance */}
        {openIncidents.length > 0 ? (
          <div className="card-urgent" role="alert">
            <div className="card-header-row" style={{ marginBottom: "0.5rem" }}>
              <div>
                <span className="status-badge status-danger" style={{ marginBottom: "0.45rem" }}>
                  Immediate Attention Needed
                </span>
                <h2 style={{ margin: 0, fontSize: "1.55rem" }}>
                  {openIncidents.length} Open Safety Alert{openIncidents.length > 1 ? "s" : ""}
                </h2>
              </div>
              <Link
                id="dash-open-incident-cta"
                href={`/incidents?id=${encodeURIComponent(openIncidents[0]?.incident_id ?? "")}`}
                className="btn btn-danger btn-pill"
              >
                Review Frame &amp; Respond Now &rarr;
              </Link>
            </div>
            <p style={{ margin: 0 }}>
              {openIncidents
                .map((inc) => `${inc.room_name} — ${formatDownTierLabel(inc.down_tier)}`)
                .join(" · ")}
            </p>
          </div>
        ) : (
          <div className="card-reassurance">
            <div className="card-header-row" style={{ marginBottom: "0.6rem" }}>
              <div>
                <span
                  className={badgeClassForState(state?.occupancy_state ?? "HOME_OCCUPIED")}
                  style={{ marginBottom: "0.5rem" }}
                >
                  {formatOccupancyLabel(state?.occupancy_state)}
                </span>
                <h2 style={{ margin: 0, fontSize: "1.55rem" }}>
                  {isAway
                    ? "Routine alerts paused while away"
                    : "All looks calm at home"}
                </h2>
              </div>
              <div className="inline-actions">
                <Link href="/trends" className="btn btn-secondary btn-sm btn-pill">
                  View 8-Week Trends
                </Link>
                <Link href="/care" className="btn btn-secondary btn-sm btn-pill">
                  Alert Rules
                </Link>
              </div>
            </div>
            <p className="muted" style={{ margin: "0 0 1rem", maxWidth: "66ch" }}>
              {todayDigest?.narrative_text ??
                (state?.last_human_activity_ms
                  ? `Most recent movement was in the ${state.last_known_room ?? "monitored rooms"} (${formatRelativeTime(state.last_human_activity_ms)}). Zero open safety alerts.`
                  : "HearthGuard is watching quietly in the background. Routine updates will appear here as cameras observe movement.")}
            </p>
            {state?.manual_away_until_ms && state.manual_away_until_ms > Date.now() && (
              <p className="small-dim" style={{ margin: "0 0 0.85rem" }}>
                Away / With Me active until{" "}
                <strong>
                  {new Date(state.manual_away_until_ms).toLocaleTimeString([], {
                    hour: "numeric",
                    minute: "2-digit",
                  })}
                </strong>
              </p>
            )}
            {canWrite && (
              <div className="inline-actions">
                <button
                  type="button"
                  id="away-2h-btn"
                  className="btn btn-secondary btn-sm btn-pill"
                  onClick={() => handleToggleAway(2)}
                  disabled={busyAction === "away"}
                >
                  With Me / Away (2h)
                </button>
                <button
                  type="button"
                  id="away-4h-btn"
                  className="btn btn-secondary btn-sm btn-pill"
                  onClick={() => handleToggleAway(4)}
                  disabled={busyAction === "away"}
                >
                  With Me / Away (4h)
                </button>
                {isAway && (
                  <button
                    type="button"
                    id="resume-home-btn"
                    className="btn btn-ok btn-sm btn-pill"
                    onClick={() => handleToggleAway(null)}
                    disabled={busyAction === "away"}
                  >
                    Resume Home Monitoring
                  </button>
                )}
              </div>
            )}
          </div>
        )}

        {/* Quick Ask HearthGuard Bar */}
        <div className="card">
          <div className="card-header-row" style={{ marginBottom: "0.6rem" }}>
            <div>
              <h2 style={{ margin: 0 }}>Ask HearthGuard</h2>
              <p className="small-dim" style={{ margin: "0.2rem 0 0" }}>
                Ask anything about today, last night, or caregiver visits &mdash; answered privately
                without sending video to external AI.
              </p>
            </div>
            <Link href="/ask" className="btn btn-ghost btn-sm">
              Open full Q&amp;A &rarr;
            </Link>
          </div>
          <form onSubmit={handleQuickAsk} className="ask-input-bar">
            <input
              type="text"
              className="field-input"
              value={quickQuestion}
              onChange={(e) => setQuickQuestion(e.target.value)}
              placeholder='Try "How was last night?" or "Was the caregiver here today?"'
              aria-label="Ask HearthGuard a question"
            />
            <button type="submit" className="btn btn-primary btn-pill">
              Ask
            </button>
          </form>
          <div className="prompt-chips" style={{ marginTop: "0.75rem" }}>
            {[
              "How was last night?",
              "Was the caregiver here today?",
              "Has activity started this morning?",
              "Anything flagged this week?",
            ].map((prompt) => (
              <Link
                key={prompt}
                href={`/ask?q=${encodeURIComponent(prompt)}`}
                className="prompt-chip"
                style={{ textDecoration: "none", display: "inline-flex", alignItems: "center" }}
              >
                {prompt}
              </Link>
            ))}
          </div>
        </div>

        {/* Two-Column Story: Daily Reassurance + Overnight Story */}
        <div className="two-col-layout two-col-asymmetric">
          {/* Today's Warm Summary & History */}
          <div className="card">
            <div className="card-header-row">
              <div>
                <h2 style={{ margin: 0 }}>Daily Reassurance</h2>
                <span className="small-dim">
                  Evening notification scheduled for {digestHourLabel} local time
                </span>
              </div>
              {canWrite && (
                <button
                  type="button"
                  id="dash-gen-digest-btn"
                  className="btn btn-secondary btn-sm btn-pill"
                  onClick={handleGenerateDigest}
                  disabled={busyAction === "digest"}
                >
                  {busyAction === "digest"
                    ? "Updating..."
                    : todayDigest
                      ? "Refresh Summary"
                      : "Generate Summary"}
                </button>
              )}
            </div>

            {todayDigest ? (
              <div className="banner" style={{ marginBottom: "0.9rem" }}>
                <div className="small-dim" style={{ marginBottom: "0.45rem" }}>
                  <strong>Today · {formatDateLong(todayDigest.local_date)}</strong> &bull; Updated{" "}
                  {formatRelativeTime(todayDigest.sent_at_ms)}
                  {todayDigest.notified_at_ms
                    ? ` · Sent ${formatRelativeTime(todayDigest.notified_at_ms)}`
                    : ""}
                </div>
                {todayDigest.narrative_text && (
                  <p
                    id="dash-today-narrative"
                    style={{ margin: "0 0 0.65rem", fontSize: "1.02rem", lineHeight: 1.6 }}
                  >
                    {todayDigest.narrative_text}
                  </p>
                )}
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  style={{ paddingLeft: 0 }}
                  onClick={() => setShowRawDigest((v) => !v)}
                >
                  {showRawDigest ? "Hide itemized breakdown" : "Show itemized breakdown"}
                </button>
                {(showRawDigest || !todayDigest.narrative_text) && (
                  <pre
                    id="dash-today-digest"
                    style={{
                      whiteSpace: "pre-wrap",
                      fontFamily: "inherit",
                      margin: "0.5rem 0 0",
                      fontSize: "0.9rem",
                      color: "var(--text-muted)",
                    }}
                  >
                    {todayDigest.summary_text}
                  </pre>
                )}
              </div>
            ) : (
              <p className="muted">
                Today&apos;s summary will build automatically as activity occurs, or click{" "}
                <strong>Generate Summary</strong> to capture activity so far.
              </p>
            )}

            <div>
              <label htmlFor="digest-history" className="small-dim">
                Earlier days
              </label>
              {historyDigests.length === 0 ? (
                <p className="small-dim" style={{ margin: "0.3rem 0 0" }}>
                  Past daily summaries stay archived here after midnight local time.
                </p>
              ) : (
                <>
                  <select
                    id="digest-history"
                    className="field-input"
                    value={selectedHistory?.local_date ?? ""}
                    onChange={(event) => setHistoryDate(event.target.value || null)}
                  >
                    <option value="">Browse a saved day...</option>
                    {historyDigests.map((digest) => (
                      <option key={digest.digest_id} value={digest.local_date}>
                        {formatDateLong(digest.local_date)}
                      </option>
                    ))}
                  </select>
                  {selectedHistory && (
                    <div className="banner" style={{ marginTop: "0.75rem", marginBottom: 0 }}>
                      <div className="small-dim" style={{ marginBottom: "0.35rem" }}>
                        <strong>{formatDateLong(selectedHistory.local_date)}</strong>
                      </div>
                      <p style={{ margin: "0 0 0.4rem" }}>
                        {selectedHistory.narrative_text ?? selectedHistory.summary_text}
                      </p>
                      {selectedHistory.narrative_text && (
                        <pre
                          id="dash-history-digest"
                          style={{
                            whiteSpace: "pre-wrap",
                            fontFamily: "inherit",
                            margin: 0,
                            fontSize: "0.86rem",
                            color: "var(--text-muted)",
                          }}
                        >
                          {selectedHistory.summary_text}
                        </pre>
                      )}
                    </div>
                  )}
                </>
              )}
            </div>
          </div>

          {/* Overnight Awareness Card */}
          <div className="card">
            <div className="card-header-row">
              <div>
                <h2 style={{ margin: 0 }}>Last Night</h2>
                <span className="small-dim">
                  Quiet window: {timeline?.overnight.window_label ?? "22:00 - 06:30"}
                </span>
              </div>
              <span
                className={`status-badge ${
                  timeline?.overnight.status === "unusual" ? "status-warn" : "status-ok"
                }`}
              >
                {timeline?.overnight.status === "unusual" ? "Worth a look" : "Calm night"}
              </span>
            </div>

            <p style={{ fontWeight: 600, margin: "0 0 0.35rem" }}>
              {timeline?.overnight.headline ?? "Quiet night — no overnight trips recorded"}
            </p>
            <p className="muted" style={{ margin: "0 0 0.9rem" }}>
              {timeline?.overnight.summary ??
                "Ordinary nighttime trips wait quietly for morning. Repeated restlessness or nighttime door openings reach you sooner."}
            </p>

            {timeline && timeline.overnight.trips.length > 0 && (
              <ul className="clean-list" style={{ marginBottom: "0.75rem" }}>
                {timeline.overnight.trips.map((trip) => (
                  <li key={trip.start_ms} style={{ display: "flex", justifyContent: "space-between" }}>
                    <span>
                      <strong className="tabular-nums">{trip.time_label}</strong> &middot;{" "}
                      {trip.rooms.join(", ")}
                    </span>
                    <span className="small-dim tabular-nums">
                      ~{trip.duration_minutes} min{trip.door_opened ? " · Door" : ""}
                    </span>
                  </li>
                ))}
              </ul>
            )}

            <Link href="/care?tab=rules" className="btn btn-ghost btn-sm" style={{ paddingLeft: 0 }}>
              Customize Night Awareness rules &rarr;
            </Link>
          </div>
        </div>

        {/* Chronological Today's Story + Caregiver Visits */}
        <div className="two-col-layout">
          <div className="card">
            <div className="card-header-row">
              <h2>Today&apos;s Story</h2>
              <span className="small-dim">
                {timeline?.moments.length ?? 0} moment
                {(timeline?.moments.length ?? 0) === 1 ? "" : "s"}
              </span>
            </div>
            {timeline && timeline.moments.length > 0 ? (
              <ol className="story-timeline">
                {timeline.moments.slice(0, 10).map((m) => (
                  <li key={m.id} className="story-item">
                    <span
                      className={`story-dot ${
                        m.severity === "danger"
                          ? "story-dot-danger"
                          : m.severity === "warning"
                            ? "story-dot-warning"
                            : m.severity === "ok"
                              ? "story-dot-ok"
                              : ""
                      }`}
                    />
                    <div className="story-time">
                      {m.time_label} &bull; {m.room_name}
                    </div>
                    <div className="story-title">{m.title}</div>
                    <div className="small-dim">{m.detail}</div>
                  </li>
                ))}
              </ol>
            ) : (
              <p className="muted" style={{ margin: 0 }}>
                As cameras notice morning movement, caregiver visits, or check-ins today, the
                chronological story of the day builds here automatically.
              </p>
            )}
          </div>

          <div className="card">
            <div className="card-header-row">
              <h2>Caregiver Visits</h2>
              <Link href="/care?tab=visits" className="btn btn-secondary btn-sm btn-pill">
                Manage Schedules
              </Link>
            </div>
            <p className="small-dim" style={{ marginTop: 0 }}>
              Strictly non-biometric doorway &amp; occupancy counts &mdash; zero facial recognition.
            </p>
            {visits.length === 0 ? (
              <p className="muted" style={{ margin: 0 }}>
                No caregiver visits recorded yet. Add an expected schedule in Care &amp; Rules to be
                notified if a visit runs late or is missed.
              </p>
            ) : (
              <ul className="clean-list">
                {visits.slice(0, 6).map((v) => (
                  <li key={v.visit_id}>
                    <div className="card-header-row" style={{ marginBottom: "0.2rem" }}>
                      <strong>
                        {new Date(v.arrived_at_ms).toLocaleString([], {
                          weekday: "short",
                          month: "short",
                          day: "numeric",
                          hour: "numeric",
                          minute: "2-digit",
                        })}
                      </strong>
                      <span
                        className={`status-badge ${
                          v.status === "MISSED" || v.status === "SHORT"
                            ? "status-warn"
                            : "status-ok"
                        }`}
                      >
                        {formatVisitStatusLabel(v.status)}
                      </span>
                    </div>
                    <div className="small-dim">
                      {v.duration_minutes !== null
                        ? `${Math.round(v.duration_minutes)} minutes in home`
                        : "Visit currently in progress"}
                      {v.notes ? ` · ${v.notes}` : ""}
                    </div>
                  </li>
                ))}
              </ul>
            )}

            {alerts.length > 0 && (
              <div style={{ marginTop: "1rem", paddingTop: "0.9rem", borderTop: "1px solid var(--border-subtle)" }}>
                <h3 style={{ margin: "0 0 0.5rem", fontSize: "1rem" }}>Recent Routine Check-Ins</h3>
                <ul className="clean-list">
                  {alerts.slice(0, 4).map((a) => (
                    <li key={a.alert_id}>
                      <span className="status-badge status-warn" style={{ marginRight: "0.45rem" }}>
                        {formatRuleTypeLabel(a.rule_type)}
                      </span>
                      <span className="small-dim">{a.message}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </div>

        {/* Monitored Rooms Grid */}
        <div className="card">
          <div className="card-header-row">
            <div>
              <h2 style={{ margin: 0 }}>Monitored Rooms ({cameras.length})</h2>
              <span className="small-dim">
                Faces are always blurred in memory before previews appear here
              </span>
            </div>
            <div className="inline-actions">
              {canWrite && ringLinked && (
                <button
                  type="button"
                  id="dash-sync-ring-btn"
                  className="btn btn-secondary btn-sm btn-pill"
                  onClick={handleSyncRing}
                  disabled={busyAction === "ring-sync"}
                >
                  {busyAction === "ring-sync" ? "Syncing..." : "Sync Ring Cameras"}
                </button>
              )}
              {canWrite && !ringLinked && (
                <button
                  type="button"
                  id="dash-connect-ring-btn"
                  className="btn btn-primary btn-sm btn-pill"
                  onClick={handleStartRingOAuth}
                  disabled={busyAction === "ring-oauth"}
                >
                  Connect Ring Account
                </button>
              )}
              <Link href="/setup/zones" className="btn btn-secondary btn-sm btn-pill">
                Edit Room Zones
              </Link>
            </div>
          </div>

          {cameras.length === 0 ? (
            <div className="frame-placeholder">
              <p style={{ margin: "0 0 0.75rem", maxWidth: "48ch" }}>
                No cameras are connected to this home yet. Link your Ring account above, or run a
                quick safe walk-through test to preview how rooms appear.
              </p>
              {canWrite && (
                <button
                  type="button"
                  id="dash-run-walkthrough-btn"
                  className="btn btn-primary btn-sm btn-pill"
                  onClick={handleQuickWalkThrough}
                  disabled={busyAction === "walk-sim"}
                >
                  {busyAction === "walk-sim" ? "Running..." : "Run Safe Demo Walk-Through"}
                </button>
              )}
            </div>
          ) : (
            <div className="camera-grid">
              {cameras.map((c) => {
                const lf = liveFramesByCam.get(c.camera_id);
                return (
                  <article
                    key={c.camera_id}
                    className="pipeline-step"
                    aria-label={`Room ${c.room_name}`}
                  >
                    {lf ? (
                      <img
                        className="frame-img"
                        src={`data:image/jpeg;base64,${lf.overlay_jpeg_b64}`}
                        alt={`Face-blurred room preview for ${c.room_name}`}
                      />
                    ) : (
                      <div className="frame-placeholder">
                        <span>Waiting for first room check</span>
                        <span className="small-dim">
                          Updates automatically on motion or tap Check Room below
                        </span>
                      </div>
                    )}
                    <div
                      className="card-header-row"
                      style={{ marginTop: "0.75rem", marginBottom: "0.25rem" }}
                    >
                      <strong style={{ fontSize: "1.02rem" }}>{c.room_name}</strong>
                      <span className={badgeClassForState(lf?.camera_state ?? c.online_status)}>
                        {formatCameraStateLabel(lf?.camera_state ?? c.online_status)}
                      </span>
                    </div>
                    <div className="small-dim">
                      {c.power_source === "battery" ? "Battery powered" : "Plug-in power"} &bull;{" "}
                      {c.zones.length} safety zone{c.zones.length === 1 ? "" : "s"}
                      {lf ? ` · Updated ${formatRelativeTime(lf.updated_at_ms)}` : ""}
                    </div>
                    {c.warnings.map((w) => (
                      <div
                        key={w}
                        className="small-dim"
                        style={{ color: "var(--warn)", marginTop: "0.3rem" }}
                      >
                        Note: {w}
                      </div>
                    ))}
                    <div className="inline-actions" style={{ marginTop: "0.75rem" }}>
                      {canWrite && (
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm btn-pill"
                          onClick={() => handleProbeCamera(c.camera_id)}
                          disabled={busyAction === `probe:${c.camera_id}`}
                        >
                          {busyAction === `probe:${c.camera_id}` ? "Checking..." : "Check Room"}
                        </button>
                      )}
                      <Link
                        href={`/setup/zones?camera=${encodeURIComponent(c.camera_id)}`}
                        className="btn btn-ghost btn-sm"
                      >
                        Zones ({c.zones.length})
                      </Link>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </section>
    </AuthenticatedPageGate>
  );
}
