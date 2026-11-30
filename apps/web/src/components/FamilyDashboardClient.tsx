"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { useAuth } from "@/context/AuthContext";
import {
  type ActivityAlertSummary,
  type CameraSummary,
  type CaregiverVisitSummary,
  type DailyDigestSummary,
  type HomeCostTelemetry,
  type HomeEntitlementSummary,
  type HomeLiveIngestionView,
  type HomeStateSummary,
  type IncidentListItem,
  fetchHomeDashboard,
  generateHomeDigestNow,
  probeHomeCameraNow,
  runHomeSimulation,
  setHomeAwayOverride,
  startHomeRingOAuth,
  syncHomeRingDevices,
  updateHomeSettings,
} from "@/lib/api";

function stateBadgeClass(state: string): string {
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

function formatRelativeOrTime(tsMs: number | null): string {
  if (!tsMs) return "None recorded yet";
  const diffSec = Math.max(0, Math.round((Date.now() - tsMs) / 1000));
  if (diffSec < 60) return `${diffSec}s ago`;
  if (diffSec < 3600) return `${Math.round(diffSec / 60)}m ago`;
  return new Date(tsMs).toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

export function FamilyDashboardClient() {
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
  const [entitlement, setEntitlement] = useState<HomeEntitlementSummary | null>(null);
  const [costTelemetry, setCostTelemetry] = useState<HomeCostTelemetry | null>(null);
  const [ingestion, setIngestion] = useState<HomeLiveIngestionView | null>(null);

  const [editingHome, setEditingHome] = useState(false);
  const [editName, setEditName] = useState("");
  const [editTz, setEditTz] = useState("America/Los_Angeles");

  const canWrite = Boolean(principal?.can_write);

  const loadDashboard = useCallback(async () => {
    if (!activeHomeId || !accessToken) return;
    setLoading(true);
    setError(null);
    try {
      const data = await fetchHomeDashboard(activeHomeId, accessToken);
      setState(data.state);
      setCameras(data.cameras);
      setVisits(data.visits);
      setAlerts(data.alerts);
      setIncidents(data.incidents);
      setDigests(data.digests);
      setEntitlement(data.entitlement);
      setCostTelemetry(data.costTelemetry);
      setIngestion(data.ingestion);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to load dashboard.");
    } finally {
      setLoading(false);
    }
  }, [activeHomeId, accessToken]);

  useEffect(() => {
    void loadDashboard();
  }, [loadDashboard]);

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
          ? `Away / With Me mode enabled for ${hours} hours.`
          : "Home safety monitoring resumed."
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
      setNotice("Updated home display name and timezone.");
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
      setNotice(`Synced ${res.camera_count} camera(s) across ${res.accounts_synced} Ring account(s).`);
      await Promise.all([loadDashboard(), refreshSession()]);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Ring sync failed.");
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
      setError(err instanceof Error ? err.message : "Unable to start Ring OAuth.");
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
          ? `Captured fresh face-blurred snapshot for ${cameraId}.`
          : `Queued snapshot probe (${res.status}) for ${cameraId}.`
      );
      await loadDashboard();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Snapshot probe failed.");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleQuickWalkThrough() {
    if (!activeHomeId || !accessToken) return;
    setBusyAction("walk-sim");
    setError(null);
    try {
      const res = await runHomeSimulation(
        activeHomeId,
        { scenario: "walk_through" },
        accessToken
      );
      setNotice(
        `Completed live walk-through verification (${res.status}) on camera ${res.camera_id}.`
      );
      await Promise.all([loadDashboard(), refreshSession()]);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Walk-through test failed.");
    } finally {
      setBusyAction(null);
    }
  }

  async function handleGenerateDigest() {
    if (!activeHomeId || !accessToken) return;
    setBusyAction("digest");
    setError(null);
    try {
      await generateHomeDigestNow(activeHomeId, accessToken);
      setNotice("Generated today's plain-language activity summary.");
      await loadDashboard();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to generate digest.");
    } finally {
      setBusyAction(null);
    }
  }

  const openIncidents = incidents.filter((i) => i.status === "OPEN");
  const latestDigest = digests[0];
  const liveFramesByCam = new Map(
    (ingestion?.live_frames ?? []).map((f) => [f.camera_id, f])
  );
  const ringLinked = (ingestion?.ring_accounts.length ?? 0) > 0;
  const visionOnline = ingestion?.worker_health.vision.online ?? false;

  return (
    <AuthenticatedPageGate
      pageTitle="Family Safety Dashboard"
      pageDescription="Live home occupancy, camera health, caregiver logs, and response status."
    >
      <section aria-labelledby="dash-heading">
        <div className="page-header">
          <div>
            <h1 id="dash-heading">{activeHome?.display_name ?? "Family Safety Dashboard"}</h1>
            <p className="page-subtitle">
              Timezone: <strong>{activeHome?.timezone ?? "America/Los_Angeles"}</strong> &bull; Home
              ID: <code className="code-chip">{activeHomeId}</code>
            </p>
          </div>
          <div className="inline-actions">
            {canWrite && (
              <button
                type="button"
                id="dash-edit-home-btn"
                className="btn btn-secondary btn-sm"
                onClick={() => setEditingHome((v) => !v)}
              >
                {editingHome ? "Cancel Rename" : "Rename Home"}
              </button>
            )}
            <button
              type="button"
              id="dash-refresh-btn"
              className="btn btn-primary btn-sm"
              onClick={loadDashboard}
              disabled={loading}
            >
              {loading ? "Refreshing..." : "Refresh"}
            </button>
          </div>
        </div>

        {editingHome && canWrite && (
          <div className="card">
            <h2 style={{ marginTop: 0 }}>Home Display Settings</h2>
            <div className="actions-grid two-col">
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
            <div className="inline-actions" style={{ marginTop: "0.75rem" }}>
              <button
                type="button"
                id="save-home-settings-btn"
                className="btn btn-ok btn-sm"
                onClick={handleSaveHomeSettings}
                disabled={busyAction === "save-home"}
              >
                Save Home Settings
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

        {openIncidents.length > 0 && (
          <div className="banner banner-danger" role="alert">
            <div className="card-header-row" style={{ marginBottom: 0 }}>
              <div>
                <strong>
                  {openIncidents.length} Open Safety Alert{openIncidents.length > 1 ? "s" : ""}:
                </strong>{" "}
                {openIncidents.map((inc) => `${inc.room_name} (${inc.down_tier})`).join(", ")}
              </div>
              <Link
                id="dash-open-incident-cta"
                href={`/incidents?id=${encodeURIComponent(openIncidents[0]?.incident_id ?? "")}`}
                className="btn btn-primary btn-sm"
              >
                Review &amp; Acknowledge Now
              </Link>
            </div>
          </div>
        )}

        <div className="two-col-layout">
          <div className="card">
            <div className="card-header-row">
              <h2>Home Occupancy &amp; Monitoring</h2>
              <span className={stateBadgeClass(state?.occupancy_state ?? "HOME_OCCUPIED")}>
                {state?.occupancy_state ?? "HOME_OCCUPIED"}
              </span>
            </div>
            <p className="muted" style={{ margin: "0.25rem 0" }}>
              Last active room: <strong>{state?.last_known_room ?? "Awaiting first motion"}</strong>{" "}
              &bull; Last human motion:{" "}
              <strong>{formatRelativeOrTime(state?.last_human_activity_ms ?? null)}</strong>
            </p>
            {state?.manual_away_until_ms && state.manual_away_until_ms > Date.now() && (
              <p className="small-dim" style={{ marginTop: "0.35rem" }}>
                Manual Away active until{" "}
                {new Date(state.manual_away_until_ms).toLocaleTimeString([], {
                  hour: "numeric",
                  minute: "2-digit",
                })}
              </p>
            )}
            {canWrite && (
              <div className="actions-grid three-col">
                <button
                  type="button"
                  id="away-2h-btn"
                  className="btn btn-secondary btn-sm"
                  onClick={() => handleToggleAway(2)}
                  disabled={busyAction === "away"}
                >
                  Away / With Me (2h)
                </button>
                <button
                  type="button"
                  id="away-4h-btn"
                  className="btn btn-secondary btn-sm"
                  onClick={() => handleToggleAway(4)}
                  disabled={busyAction === "away"}
                >
                  Away / With Me (4h)
                </button>
                <button
                  type="button"
                  id="resume-home-btn"
                  className="btn btn-ok btn-sm"
                  onClick={() => handleToggleAway(null)}
                  disabled={busyAction === "away"}
                >
                  Resume Monitoring
                </button>
              </div>
            )}
          </div>

          <div className="card">
            <div className="card-header-row">
              <h2>Video Ingestion &amp; Pipeline</h2>
              <span className={visionOnline ? "status-badge status-ok" : "status-badge status-warn"}>
                {visionOnline ? "Vision Worker Online" : "Embedded Ready"}
              </span>
            </div>
            <p className="muted" style={{ margin: "0.25rem 0" }}>
              Ring Link:{" "}
              <strong>{ringLinked ? "Connected (Active)" : "Not linked yet"}</strong> &bull; Jobs
              Processed: <strong>{ingestion?.queue_counts.DONE ?? 0}</strong> (Pending:{" "}
              {ingestion?.queue_counts.PENDING ?? 0})
            </p>
            <div className="inline-actions" style={{ marginTop: "0.85rem" }}>
              <Link id="dash-view-live-ingestion" href="/ingestion" className="btn btn-accent btn-sm">
                Open Live Video Inspector
              </Link>
              {canWrite && ringLinked && (
                <button
                  type="button"
                  id="dash-sync-ring-btn"
                  className="btn btn-secondary btn-sm"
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
                  className="btn btn-secondary btn-sm"
                  onClick={handleStartRingOAuth}
                  disabled={busyAction === "ring-oauth"}
                >
                  Connect Ring (OAuth)
                </button>
              )}
              {canWrite && (
                <button
                  type="button"
                  id="dash-run-walkthrough-btn"
                  className="btn btn-secondary btn-sm"
                  onClick={handleQuickWalkThrough}
                  disabled={busyAction === "walk-sim"}
                >
                  {busyAction === "walk-sim" ? "Running..." : "Test Pipeline"}
                </button>
              )}
            </div>
          </div>
        </div>

        <div className="card">
          <div className="card-header-row">
            <h2>Monitored Cameras ({cameras.length})</h2>
            <Link href="/setup/zones" className="btn btn-secondary btn-sm">
              Manage Zones
            </Link>
          </div>
          {cameras.length === 0 ? (
            <div className="frame-placeholder">
              <p style={{ margin: "0 0 0.6rem" }}>
                No cameras registered in this home yet. Share cameras in the Ring app (then click
                Sync Ring Cameras) or click <strong>Test Pipeline</strong> above to spin up an
                interactive demo camera immediately.
              </p>
            </div>
          ) : (
            <div className="camera-grid">
              {cameras.map((c) => {
                const lf = liveFramesByCam.get(c.camera_id);
                return (
                  <article
                    key={c.camera_id}
                    className="pipeline-step"
                    aria-label={`Camera ${c.room_name}`}
                  >
                    {lf ? (
                      <img
                        className="frame-img"
                        src={`data:image/jpeg;base64,${lf.overlay_jpeg_b64}`}
                        alt={`Face-blurred pose overlay for ${c.room_name}`}
                      />
                    ) : (
                      <div className="frame-placeholder">
                        <span>No live frame captured yet</span>
                        <span className="small-dim">
                          Trigger motion or click Capture Snapshot below
                        </span>
                      </div>
                    )}
                    <div className="card-header-row" style={{ marginTop: "0.65rem", marginBottom: "0.3rem" }}>
                      <strong>{c.room_name}</strong>
                      <span className={stateBadgeClass(lf?.camera_state ?? c.online_status)}>
                        {lf?.camera_state ?? c.online_status}
                      </span>
                    </div>
                    <div className="small-dim">
                      Power: {c.power_source} &bull; Zones: {c.zones.length}
                      {lf ? ` • Persons: ${lf.person_count} • ${lf.inference_ms.toFixed(1)} ms` : ""}
                    </div>
                    {c.warnings.map((w) => (
                      <div key={w} className="small-dim" style={{ color: "#fbbf24", marginTop: "0.25rem" }}>
                        Warning: {w}
                      </div>
                    ))}
                    <div className="inline-actions" style={{ marginTop: "0.65rem" }}>
                      {canWrite && (
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          onClick={() => handleProbeCamera(c.camera_id)}
                          disabled={busyAction === `probe:${c.camera_id}`}
                        >
                          {busyAction === `probe:${c.camera_id}`
                            ? "Probing..."
                            : "Capture Snapshot"}
                        </button>
                      )}
                      <Link
                        href={`/setup/zones?camera=${encodeURIComponent(c.camera_id)}`}
                        className="btn btn-secondary btn-sm"
                      >
                        Edit Zones ({c.zones.length})
                      </Link>
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>

        <div className="two-col-layout">
          <div className="card">
            <div className="card-header-row">
              <h2>Caregiver Visit Log (Non-Biometric)</h2>
              <Link href="/care" className="btn btn-secondary btn-sm">
                Schedules
              </Link>
            </div>
            {visits.length === 0 ? (
              <p className="muted" style={{ margin: 0 }}>
                No caregiver visits recorded yet. Visits are inferred strictly from anonymous
                entry-doorway and multi-person occupancy counts (zero facial recognition).
              </p>
            ) : (
              <ul className="clean-list">
                {visits.slice(0, 8).map((v) => (
                  <li key={v.visit_id}>
                    <strong>{v.status}</strong> &bull;{" "}
                    {new Date(v.arrived_at_ms).toLocaleString([], {
                      month: "short",
                      day: "numeric",
                      hour: "numeric",
                      minute: "2-digit",
                    })}
                    {v.duration_minutes !== null ? ` (${v.duration_minutes} min)` : " (active)"}
                    {v.notes ? <div className="small-dim">{v.notes}</div> : null}
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="card">
            <div className="card-header-row">
              <h2>Daily Summary &amp; Routine Alerts</h2>
              {canWrite && (
                <button
                  type="button"
                  id="dash-gen-digest-btn"
                  className="btn btn-secondary btn-sm"
                  onClick={handleGenerateDigest}
                  disabled={busyAction === "digest"}
                >
                  {busyAction === "digest" ? "Generating..." : "Generate Today's Summary"}
                </button>
              )}
            </div>
            {latestDigest ? (
              <div className="banner" style={{ marginBottom: alerts.length ? "0.75rem" : 0 }}>
                <div className="small-dim" style={{ marginBottom: "0.25rem" }}>
                  Digest for <strong>{latestDigest.local_date}</strong>
                </div>
                <pre
                  style={{
                    whiteSpace: "pre-wrap",
                    fontFamily: "inherit",
                    margin: 0,
                    color: "#f8fafc",
                  }}
                >
                  {latestDigest.summary_text}
                </pre>
              </div>
            ) : (
              <p className="muted">
                Nightly digests send automatically at 8:00 PM local time (or click Generate
                Today&apos;s Summary above).
              </p>
            )}

            {alerts.length > 0 && (
              <ul className="clean-list">
                {alerts.slice(0, 5).map((a) => (
                  <li key={a.alert_id}>
                    <span className="status-badge status-warn">{a.rule_type}</span>{" "}
                    <span>{a.message}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>

        <div className="two-col-layout">
          {entitlement && (
            <div className="card">
              <h2 style={{ marginTop: 0 }}>Plan &amp; Monitoring Entitlement</h2>
              <div
                className={entitlement.allowed ? "banner banner-ok" : "banner banner-warn"}
                style={{ marginBottom: 0 }}
              >
                <strong>{entitlement.entitlement_status}</strong> ({entitlement.plan_tier} via{" "}
                {entitlement.billing_provider}) &mdash; Up to {entitlement.max_cameras} cameras
              </div>
            </div>
          )}

          {costTelemetry && (
            <div className="card">
              <h2 style={{ marginTop: 0 }}>Monthly Compute &amp; Messaging ({costTelemetry.billing_month})</h2>
              <div className="metric-grid" style={{ marginTop: 0 }}>
                <div className="metric-box">
                  <div className="small-dim">Inference Frames</div>
                  <div className="metric-value">
                    {costTelemetry.inference_frames.toLocaleString()}
                  </div>
                </div>
                <div className="metric-box">
                  <div className="small-dim">RTSPS Egress</div>
                  <div className="metric-value">{costTelemetry.rtsps_egress_mb.toFixed(1)} MB</div>
                </div>
                <div className="metric-box">
                  <div className="small-dim">SMS / Voice</div>
                  <div className="metric-value">
                    {costTelemetry.sms_segments} / {costTelemetry.voice_minutes.toFixed(1)}m
                  </div>
                </div>
                <div className="metric-box">
                  <div className="small-dim">Est. COGS</div>
                  <div className="metric-value">
                    ${costTelemetry.total_estimated_usd.toFixed(3)}
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      </section>
    </AuthenticatedPageGate>
  );
}
