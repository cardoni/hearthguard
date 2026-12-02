"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { useAuth } from "@/context/AuthContext";
import { type RpmMobilityReport, fetchRpmHomeMobility } from "@/lib/api";
import { formatOccupancyLabel } from "@/lib/humanize";

interface HomeFleetRow {
  homeId: string;
  displayName: string;
  orgId: string;
  cameraCount: number;
  openIncidents: number;
  occupancyState: string;
  rpm: RpmMobilityReport | null;
}

export function AgencyPortalClient() {
  const { homes, accessToken, principal, setActiveHomeId } = useAuth();
  const [rows, setRows] = useState<HomeFleetRow[]>([]);
  const [days, setDays] = useState<7 | 28>(28);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copiedHomeId, setCopiedHomeId] = useState<string | null>(null);

  const loadFleet = useCallback(async () => {
    if (!accessToken || homes.length === 0) {
      setRows([]);
      return;
    }
    setLoading(true);
    try {
      const results = await Promise.all(
        homes.map(async (h) => {
          const rpm = await fetchRpmHomeMobility(h.home_id, accessToken, days).catch(() => null);
          return {
            homeId: h.home_id,
            displayName: h.display_name,
            orgId: h.org_id,
            cameraCount: h.camera_count,
            openIncidents: h.open_incident_count,
            occupancyState: h.occupancy_state,
            rpm,
          };
        })
      );
      setRows(results);
      setError(null);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to load multi-home fleet metrics.");
    } finally {
      setLoading(false);
    }
  }, [homes, accessToken, days]);

  useEffect(() => {
    void loadFleet();
  }, [loadFleet]);

  const totalOpenAlerts = rows.reduce((acc, r) => acc + r.openIncidents, 0);
  const totalCameras = rows.reduce((acc, r) => acc + r.cameraCount, 0);
  const gaitSamples = rows
    .map((r) => r.rpm?.summary.avg_walking_speed_mps)
    .filter((v): v is number => typeof v === "number");
  const fleetAvgGait =
    gaitSamples.length > 0
      ? gaitSamples.reduce((a, b) => a + b, 0) / gaitSamples.length
      : null;

  function handleDownloadJson(row: HomeFleetRow) {
    if (!row.rpm) return;
    const blob = new Blob([JSON.stringify(row.rpm, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `hearthguard-rpm-${row.homeId}-${days}d.json`;
    a.click();
    URL.revokeObjectURL(url);
  }

  function handleCopyApiUrl(homeId: string) {
    if (typeof navigator === "undefined" || !navigator.clipboard) return;
    void navigator.clipboard.writeText(`/v1/rpm/homes/${homeId}/mobility?days=${days}`);
    setCopiedHomeId(homeId);
    window.setTimeout(() => setCopiedHomeId(null), 2000);
  }

  return (
    <AuthenticatedPageGate
      pageTitle="Care Agency & Clinical Fleet Portal"
      pageDescription="Multi-home safety status, passive walking pace & mobility trends, and RPM/RTM API exports across every monitored residence."
    >
      <section aria-labelledby="agency-heading">
        <div className="page-header">
          <div>
            <span className="page-eyebrow">
              B2B Care Fleet &bull; {principal?.org_id ?? "Organization"}
            </span>
            <h1 id="agency-heading">Care Agency &amp; RPM Fleet Portal</h1>
            <p className="page-subtitle">
              Passive walking pace and mobility intelligence across all residences &mdash; strictly
              video-only, no facial recognition, and general-wellness monitoring (never auto-calls
              911).
            </p>
          </div>
          <div className="inline-actions">
            {([7, 28] as const).map((d) => (
              <button
                key={d}
                type="button"
                className={`btn btn-sm btn-pill ${days === d ? "btn-primary" : "btn-secondary"}`}
                onClick={() => setDays(d)}
              >
                {d}-Day Window
              </button>
            ))}
            <button
              type="button"
              className="btn btn-secondary btn-sm btn-pill"
              onClick={loadFleet}
              disabled={loading}
            >
              {loading ? "Refreshing..." : "Refresh Fleet"}
            </button>
          </div>
        </div>

        {error && (
          <div className="banner banner-danger" role="alert">
            {error}
          </div>
        )}

        {/* Fleet KPI Strip */}
        <div className="pipeline-flow">
          <div className="pipeline-step">
            <div className="pipeline-step-num">Monitored Residences</div>
            <div className="pipeline-step-title tabular-nums">{rows.length}</div>
            <div className="small-dim">Scoped to your organization token</div>
          </div>
          <div className="pipeline-step">
            <div className="pipeline-step-num">Open Safety Alerts</div>
            <div className="pipeline-step-title tabular-nums">{totalOpenAlerts}</div>
            <div className="small-dim">
              {totalOpenAlerts === 0 ? "All residences calm" : "Requires family or staff review"}
            </div>
          </div>
          <div className="pipeline-step">
            <div className="pipeline-step-num">Active Cameras</div>
            <div className="pipeline-step-title tabular-nums">{totalCameras}</div>
            <div className="small-dim">Ring, LAN RTSP &amp; local edge</div>
          </div>
          <div className="pipeline-step">
            <div className="pipeline-step-num">Fleet Avg Gait Speed</div>
            <div className="pipeline-step-title tabular-nums">
              {fleetAvgGait !== null ? `${fleetAvgGait.toFixed(2)} m/s` : "Calibrating"}
            </div>
            <div className="small-dim">Passive camera mobility ({days}d)</div>
          </div>
        </div>

        {/* Multi-Home Roster Table */}
        <div className="card">
          <div className="card-header-row">
            <h2 style={{ margin: 0 }}>Residence Roster &amp; Mobility Trends ({days}d)</h2>
            <Link href="/setup" className="btn btn-secondary btn-sm btn-pill">
              + Onboard Camera
            </Link>
          </div>

          {rows.length === 0 ? (
            <p className="muted" style={{ marginBottom: 0 }}>
              No residences linked to this account yet.
            </p>
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Residence</th>
                    <th>Status</th>
                    <th>Cameras</th>
                    <th>Gait Speed</th>
                    <th>Chair-Rises / Support</th>
                    <th>Near-Misses / Hazards</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.homeId}>
                      <td>
                        <strong>{r.displayName}</strong>
                        <div className="small-dim">
                          <code className="code-chip">{r.homeId}</code>
                        </div>
                      </td>
                      <td>
                        {r.openIncidents > 0 ? (
                          <span className="status-badge status-danger">
                            {r.openIncidents} Open Alert{r.openIncidents === 1 ? "" : "s"}
                          </span>
                        ) : (
                          <span className="status-badge status-ok">
                            {formatOccupancyLabel(r.occupancyState)}
                          </span>
                        )}
                      </td>
                      <td className="tabular-nums">{r.cameraCount}</td>
                      <td className="tabular-nums">
                        {r.rpm?.summary.avg_walking_speed_mps != null
                          ? `${r.rpm.summary.avg_walking_speed_mps.toFixed(2)} m/s`
                          : "—"}
                        {r.rpm?.summary.avg_cadence_spm != null && (
                          <div className="small-dim">
                            {Math.round(r.rpm.summary.avg_cadence_spm)} spm
                          </div>
                        )}
                      </td>
                      <td className="tabular-nums">
                        {r.rpm?.summary.total_sit_to_stand ?? 0} rises
                        <div className="small-dim">
                          {r.rpm?.summary.total_support_leaning_events ?? 0} support events
                        </div>
                      </td>
                      <td className="tabular-nums">
                        {r.rpm?.summary.total_near_misses ?? 0} near-miss &bull;{" "}
                        {r.rpm?.summary.total_hazards ?? 0} hazard
                      </td>
                      <td>
                        <div className="inline-actions">
                          <Link
                            href="/trends"
                            className="btn btn-secondary btn-sm btn-pill"
                            onClick={() => setActiveHomeId(r.homeId)}
                          >
                            Trends
                          </Link>
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            disabled={!r.rpm}
                            onClick={() => handleDownloadJson(r)}
                          >
                            Export JSON
                          </button>
                          <button
                            type="button"
                            className="btn btn-ghost btn-sm"
                            onClick={() => handleCopyApiUrl(r.homeId)}
                          >
                            {copiedHomeId === r.homeId ? "Copied!" : "API Path"}
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div className="card">
          <h2 style={{ marginTop: 0 }}>EHR / Care-Platform RPM API</h2>
          <p className="muted" style={{ marginTop: 0 }}>
            Pull structured passive gait speed, cadence, sit-to-stand duration, and near-miss counts
            directly into your care-management or RPM workflow using your scoped{" "}
            <code className="code-chip">org_admin</code> bearer token:
          </p>
          <pre
            style={{
              background: "var(--surface-soft)",
              border: "1px solid var(--border-subtle)",
              borderRadius: 10,
              padding: "0.85rem",
              overflowX: "auto",
              fontSize: "0.84rem",
              margin: 0,
            }}
          >
            {`GET /v1/rpm/homes/{home_id}/mobility?days=${days}\nAuthorization: Bearer <your_org_admin_token>`}
          </pre>
        </div>
      </section>
    </AuthenticatedPageGate>
  );
}
