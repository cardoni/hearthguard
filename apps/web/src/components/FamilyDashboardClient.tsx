"use client";

import { useState } from "react";
import {
  type CameraSummary,
  type CaregiverVisitSummary,
  type DailyDigestSummary,
  type HomeStateSummary,
  fetchHomeDashboard,
  setHomeAwayOverride,
} from "@/lib/api";

export function FamilyDashboardClient() {
  const [homeId, setHomeId] = useState("home_demo");
  const [adminKey, setAdminKey] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [state, setState] = useState<HomeStateSummary | null>(null);
  const [cameras, setCameras] = useState<CameraSummary[]>([]);
  const [visits, setVisits] = useState<CaregiverVisitSummary[]>([]);
  const [digests, setDigests] = useState<DailyDigestSummary[]>([]);

  async function loadDashboard() {
    if (!adminKey.trim()) {
      setError("Enter your Admin API Key to load the home dashboard.");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const data = await fetchHomeDashboard(homeId.trim(), adminKey.trim());
      setState(data.state);
      setCameras(data.cameras);
      setVisits(data.visits);
      setDigests(data.digests);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to load dashboard.");
    } finally {
      setLoading(false);
    }
  }

  async function toggleAway(hours: number | null) {
    if (!adminKey.trim()) return;
    setError(null);
    try {
      const untilMs = hours !== null ? Date.now() + hours * 3_600_000 : null;
      const updated = await setHomeAwayOverride(homeId.trim(), untilMs, adminKey.trim());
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
              value={homeId}
              onChange={(e) => setHomeId(e.target.value)}
              style={{ width: "100%", padding: "0.6rem", borderRadius: 8, marginTop: 4 }}
            />
          </label>
          <label>
            <span className="muted">Admin API Key</span>
            <input
              type="password"
              value={adminKey}
              onChange={(e) => setAdminKey(e.target.value)}
              placeholder="Bearer admin key"
              style={{ width: "100%", padding: "0.6rem", borderRadius: 8, marginTop: 4 }}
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
