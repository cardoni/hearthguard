"use client";

import { useState } from "react";
import {
  type CameraSummary,
  type CaregiverVisitSummary,
  type DailyDigestSummary,
  type HomeCostTelemetry,
  type HomeEntitlementSummary,
  type HomeStateSummary,
  fetchHomeDashboard,
  setHomeAwayOverride,
} from "@/lib/api";

export function FamilyDashboardClient() {
  const [homeId, setHomeId] = useState("home_demo");
  const [accessToken, setAccessToken] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [state, setState] = useState<HomeStateSummary | null>(null);
  const [cameras, setCameras] = useState<CameraSummary[]>([]);
  const [visits, setVisits] = useState<CaregiverVisitSummary[]>([]);
  const [digests, setDigests] = useState<DailyDigestSummary[]>([]);
  const [entitlement, setEntitlement] = useState<HomeEntitlementSummary | null>(null);
  const [costTelemetry, setCostTelemetry] = useState<HomeCostTelemetry | null>(null);

  async function loadDashboard() {
    if (!accessToken.trim()) {
      setError("Enter your Home Access Token or Admin Key to load the dashboard.");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const data = await fetchHomeDashboard(homeId.trim(), accessToken.trim());
      setState(data.state);
      setCameras(data.cameras);
      setVisits(data.visits);
      setDigests(data.digests);
      setEntitlement(data.entitlement);
      setCostTelemetry(data.costTelemetry);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to load dashboard.");
    } finally {
      setLoading(false);
    }
  }

  async function toggleAway(hours: number | null) {
    if (!accessToken.trim()) return;
    setError(null);
    try {
      const untilMs = hours !== null ? Date.now() + hours * 3_600_000 : null;
      const updated = await setHomeAwayOverride(homeId.trim(), untilMs, accessToken.trim());
      setState(updated);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to update Away mode.");
    }
  }

  const latestDigest = digests[0];

  return (
    <section aria-labelledby="dash-heading">
      <div className="card">
        <h1 id="dash-heading" style={{ marginTop: 0 }}>
          Family Safety Dashboard
        </h1>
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
        <div className="actions-grid" style={{ marginTop: "0.75rem" }}>
          <button type="button" className="btn btn-primary" onClick={loadDashboard} disabled={loading}>
            {loading ? "Loading..." : "Refresh Dashboard"}
          </button>
        </div>
        {error && (
          <div className="banner banner-danger" role="alert" style={{ marginTop: "0.75rem" }}>
            {error}
          </div>
        )}
      </div>

      {state && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Home Occupancy: {state.occupancy_state}</h2>
          <p className="muted">
            Last known room: <strong>{state.last_known_room ?? "Unknown"}</strong>
          </p>
          <div className="actions-grid two-col">
            <button type="button" className="btn btn-secondary" onClick={() => toggleAway(4)}>
              Mark Away / With Me (4h)
            </button>
            <button type="button" className="btn btn-ok" onClick={() => toggleAway(null)}>
              Resume Home Monitoring
            </button>
          </div>
        </div>
      )}

      {entitlement && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Plan &amp; Monitoring Entitlement</h2>
          <div className={entitlement.allowed ? "banner banner-ok" : "banner banner-warn"}>
            <strong>{entitlement.entitlement_status}</strong> ({entitlement.plan_tier} via{" "}
            {entitlement.billing_provider}) &mdash; Up to {entitlement.max_cameras} cameras
          </div>
        </div>
      )}

      {costTelemetry && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>
            Monthly Compute &amp; Messaging Telemetry ({costTelemetry.billing_month})
          </h2>
          <div className={costTelemetry.within_budget ? "banner banner-ok" : "banner banner-warn"}>
            Estimated COGS: <strong>${costTelemetry.total_estimated_usd.toFixed(4)}</strong> / $
            {costTelemetry.target_monthly_cogs_usd.toFixed(2)} target (
            {costTelemetry.budget_utilization_pct.toFixed(1)}%)
          </div>
          <div className="metric-grid">
            <div className="metric-box">
              <div className="muted">Inference Frames</div>
              <div className="metric-value">{costTelemetry.inference_frames.toLocaleString()}</div>
            </div>
            <div className="metric-box">
              <div className="muted">RTSPS Egress</div>
              <div className="metric-value">{costTelemetry.rtsps_egress_mb.toFixed(1)} MB</div>
            </div>
            <div className="metric-box">
              <div className="muted">SMS / Voice</div>
              <div className="metric-value">
                {costTelemetry.sms_segments} / {costTelemetry.voice_minutes.toFixed(1)}m
              </div>
            </div>
            <div className="metric-box">
              <div className="muted">VLM Calls</div>
              <div className="metric-value">{costTelemetry.vlm_calls}</div>
            </div>
          </div>
        </div>
      )}

      {latestDigest && (
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Nightly Digest ({latestDigest.local_date})</h2>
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
      )}

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Caregiver Visit Log (Non-Biometric)</h2>
        {visits.length === 0 ? (
          <p className="muted">No visits loaded yet.</p>
        ) : (
          <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
            {visits.map((v) => (
              <li
                key={v.visit_id}
                style={{ padding: "0.5rem 0", borderBottom: "1px solid #334155" }}
              >
                <strong>{v.status}</strong> &bull;{" "}
                {new Date(v.arrived_at_ms).toLocaleTimeString([], {
                  hour: "numeric",
                  minute: "2-digit",
                })}
                {v.duration_minutes !== null ? ` (${v.duration_minutes} min)` : " (active)"}
                {v.notes ? <div className="muted">{v.notes}</div> : null}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Camera Health ({cameras.length})</h2>
        {cameras.length === 0 ? (
          <p className="muted">No cameras loaded yet.</p>
        ) : (
          <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
            {cameras.map((c) => (
              <li
                key={c.camera_id}
                style={{ padding: "0.5rem 0", borderBottom: "1px solid #334155" }}
              >
                <strong>{c.room_name}</strong> ({c.online_status}, power: {c.power_source}, zones:{" "}
                {c.zones.length})
                {c.warnings.map((w) => (
                  <div key={w} className="muted">
                    Warning: {w}
                  </div>
                ))}
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
