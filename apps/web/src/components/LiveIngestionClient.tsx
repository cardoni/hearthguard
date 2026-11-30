"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { WhepLiveStreamPanel } from "@/components/WhepLiveStreamPanel";
import { useAuth } from "@/context/AuthContext";
import {
  type CameraSummary,
  type HomeLiveIngestionView,
  fetchHomeCameras,
  fetchHomeLiveIngestion,
  probeHomeCameraNow,
  runHomeSimulation,
  syncHomeRingDevices,
} from "@/lib/api";

function stateBadge(state: string): string {
  if (state === "INCIDENT" || state === "DOWN_SUSPECTED" || state === "FAILED") {
    return "status-badge status-danger";
  }
  if (state === "ACTIVE" || state === "DONE" || state === "ONLINE") {
    return "status-badge status-ok";
  }
  if (state === "WATCH" || state === "PROCESSING" || state === "PENDING") {
    return "status-badge status-warn";
  }
  return "status-badge";
}

function fmtTime(tsMs: number | null): string {
  if (!tsMs) return "—";
  return new Date(tsMs).toLocaleTimeString([], {
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function LiveIngestionClient() {
  const { activeHomeId, activeHome, accessToken, principal, refreshSession } = useAuth();
  const [data, setData] = useState<HomeLiveIngestionView | null>(null);
  const [cameras, setCameras] = useState<CameraSummary[]>([]);
  const [autoPoll, setAutoPoll] = useState(true);
  const [lastRefreshedMs, setLastRefreshedMs] = useState<number | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [liveWhepCam, setLiveWhepCam] = useState<{ id: string; name: string } | null>(null);

  const canWrite = Boolean(principal?.can_write);

  const loadLiveState = useCallback(async () => {
    if (!activeHomeId || !accessToken) return;
    try {
      const [ing, cams] = await Promise.all([
        fetchHomeLiveIngestion(activeHomeId, accessToken),
        fetchHomeCameras(activeHomeId, accessToken),
      ]);
      setData(ing);
      setCameras(cams);
      setLastRefreshedMs(Date.now());
      setError(null);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to fetch live ingestion state.");
    }
  }, [activeHomeId, accessToken]);

  useEffect(() => {
    void loadLiveState();
  }, [loadLiveState]);

  useEffect(() => {
    if (!autoPoll || !activeHomeId || !accessToken) return;
    const id = window.setInterval(() => {
      void loadLiveState();
    }, 2500);
    return () => window.clearInterval(id);
  }, [autoPoll, activeHomeId, accessToken, loadLiveState]);

  async function handleSimulation(scenario: "walk_through" | "fall_drill") {
    if (!activeHomeId || !accessToken) return;
    setBusy(scenario);
    setError(null);
    setNotice(null);
    try {
      const res = await runHomeSimulation(activeHomeId, { scenario }, accessToken);
      setNotice(
        scenario === "fall_drill"
          ? `Synthetic Fall Drill completed (${res.status}) in isolated sandbox (${res.camera_id}). Open Incidents to review the face-blurred alert and test acknowledgment.`
          : `Synthetic Walk-Through Drill completed (${res.status}) in isolated sandbox (${res.camera_id}).`
      );
      await Promise.all([loadLiveState(), refreshSession()]);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Simulation failed.");
    } finally {
      setBusy(null);
    }
  }

  async function handleProbe(cameraId: string) {
    if (!activeHomeId || !accessToken) return;
    setBusy(`probe:${cameraId}`);
    setError(null);
    setNotice(null);
    try {
      const res = await probeHomeCameraNow(activeHomeId, cameraId, accessToken);
      if (res.has_live_frame) {
        setNotice(`Captured fresh face-blurred snapshot from ${cameraId}.`);
      } else {
        setError(
          res.last_error ||
            `No cloud snapshot returned yet for ${cameraId}. Click 'Live Camera Stream (WebRTC)' on the camera card to wake it directly.`
        );
      }
      await loadLiveState();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Snapshot probe failed.");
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
      setNotice(`Synced ${res.camera_count} Ring camera(s) and probed initial room snapshots.`);
      await Promise.all([loadLiveState(), refreshSession()]);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Ring sync failed.");
    } finally {
      setBusy(null);
    }
  }

  const visionWorker = data?.worker_health.vision;
  const visionDetails = (visionWorker?.details ?? {}) as Record<string, unknown>;
  const modelName =
    typeof visionDetails.model_name === "string"
      ? visionDetails.model_name
      : "rtmdet-tiny + rtmpose-s (COCO ONNX)";
  const framesByCam = new Map((data?.live_frames ?? []).map((f) => [f.camera_id, f]));
  const drillFrames = (data?.live_frames ?? []).filter((f) => f.source_kind.startsWith("drill:"));

  return (
    <AuthenticatedPageGate
      pageTitle="Live Video Ingestion & Pose Pipeline"
      pageDescription="Real-time Ring webhook intake, durable Postgres job queue, CPU ONNX pose inference, and face-blurred camera overlays."
    >
      <section aria-labelledby="ing-heading">
        <div className="page-header">
          <div>
            <h1 id="ing-heading">Live Video Ingestion &amp; Pose Pipeline</h1>
            <p className="page-subtitle">
              Monitoring <strong>{activeHome?.display_name}</strong> &bull; Strictly video-only
              (zero audio decode) &bull; Last polled: <strong>{fmtTime(lastRefreshedMs)}</strong>
            </p>
          </div>
          <div className="inline-actions">
            <button
              type="button"
              id="ing-toggle-autopoll"
              className={`btn btn-sm ${autoPoll ? "btn-ok" : "btn-secondary"}`}
              onClick={() => setAutoPoll((v) => !v)}
            >
              {autoPoll ? "Live Auto-Refresh: ON (2.5s)" : "Auto-Refresh: Paused"}
            </button>
            <button
              type="button"
              id="ing-manual-refresh"
              className="btn btn-secondary btn-sm"
              onClick={loadLiveState}
            >
              Refresh Now
            </button>
          </div>
        </div>

        {error && (
          <div className="banner banner-danger" role="alert">
            {error}
          </div>
        )}
        {notice && (
          <div className="banner banner-ok" role="status" aria-live="polite">
            {notice}{" "}
            {notice.includes("Fall Drill") && (
              <Link href="/incidents" style={{ color: "#fff", fontWeight: 700, marginLeft: "0.5rem" }}>
                Go to Incidents &rarr;
              </Link>
            )}
          </div>
        )}

        {/* Active Video-Only WebRTC WHEP Live Stream Panel */}
        {liveWhepCam && activeHomeId && accessToken && (
          <WhepLiveStreamPanel
            homeId={activeHomeId}
            cameraId={liveWhepCam.id}
            cameraName={liveWhepCam.name}
            accessToken={accessToken}
            onFrameIngested={() => {
              void loadLiveState();
            }}
            onClose={() => setLiveWhepCam(null)}
          />
        )}

        {/* 4-Stage Real-Time Pipeline Status */}
        <div className="pipeline-flow" aria-label="Live pipeline stage counters">
          <div className="pipeline-step">
            <div className="pipeline-step-num">1. Ring Ingest</div>
            <div className="pipeline-step-title">
              {data?.ring_accounts.length ? `${data.ring_accounts.length} Linked Account` : "No Ring Link"}
            </div>
            <div className="small-dim">
              Deduplicated webhooks: <strong>{data?.recent_webhooks.length ?? 0}</strong>
              <br />
              Last webhook: {fmtTime(data?.last_webhook_received_ms ?? null)}
            </div>
          </div>

          <div className="pipeline-step">
            <div className="pipeline-step-num">2. Postgres Queue</div>
            <div className="pipeline-step-title">
              {data?.queue_counts.PENDING ?? 0} Pending / {data?.queue_counts.PROCESSING ?? 0} Active
            </div>
            <div className="small-dim">
              Completed: <strong>{data?.queue_counts.DONE ?? 0}</strong> &bull; Failed:{" "}
              <strong>{data?.queue_counts.FAILED ?? 0}</strong>
            </div>
          </div>

          <div className="pipeline-step">
            <div className="pipeline-step-num">3. Pose CV Worker</div>
            <div className="pipeline-step-title">
              {visionWorker?.online ? "Worker Online" : "Embedded Fallback"}
            </div>
            <div className="small-dim">
              Engine: <code>{modelName}</code>
              <br />
              Heartbeat age:{" "}
              {visionWorker?.age_sec !== null && visionWorker?.age_sec !== undefined
                ? `${visionWorker.age_sec}s`
                : "Standby"}
              {visionDetails.token_cipher_ok === false && typeof visionDetails.note === "string" && (
                <div style={{ color: "#fbbf24", marginTop: "0.25rem" }}>
                  {visionDetails.note}
                </div>
              )}
            </div>
          </div>

          <div className="pipeline-step">
            <div className="pipeline-step-num">4. Telemetry &amp; Safety</div>
            <div className="pipeline-step-title">
              {data?.recent_telemetry.length ?? 0} Recent Events
            </div>
            <div className="small-dim">
              Live overlays: <strong>{data?.live_frames.length ?? 0}</strong> (1h ephemeral TTL,
              faces blurred)
            </div>
          </div>
        </div>

        {/* Live Face-Blurred Pose Overlay Feed */}
        <div className="card">
          <div className="card-header-row">
            <h2>Synced Camera Feeds &amp; Pose Overlays ({cameras.length})</h2>
            <span className="small-dim">
              Zones are optional for live video &mdash; add zones anytime to suppress bed/couch false alarms
            </span>
          </div>

          {cameras.length === 0 ? (
            <div className="frame-placeholder">
              <span>
                No cameras synced yet. Share cameras in the Ring app or click{" "}
                <strong>Sync Shared Ring Cameras</strong> below.
              </span>
            </div>
          ) : (
            <div className="camera-grid">
              {cameras.map((cam) => {
                const frame = framesByCam.get(cam.camera_id);
                const isStreamingThis = liveWhepCam?.id === cam.camera_id;
                return (
                  <article key={cam.camera_id} className="pipeline-step">
                    {frame ? (
                      <img
                        className="frame-img"
                        src={`data:image/jpeg;base64,${frame.overlay_jpeg_b64}`}
                        alt={`Live face-blurred pose overlay for ${cam.room_name}`}
                      />
                    ) : (
                      <div className="frame-placeholder">
                        <span>
                          No frame captured yet &mdash; click <strong>Live Stream (WebRTC)</strong> or{" "}
                          <strong>Probe Snapshot</strong> below
                        </span>
                      </div>
                    )}
                    <div
                      className="card-header-row"
                      style={{ marginTop: "0.65rem", marginBottom: "0.25rem" }}
                    >
                      <strong>{cam.room_name}</strong>
                      <span className={stateBadge(frame?.camera_state ?? cam.online_status)}>
                        {frame?.camera_state ?? cam.online_status}
                      </span>
                    </div>
                    <div className="small-dim">
                      {frame ? (
                        <>
                          Persons: <strong>{frame.person_count}</strong> &bull; Infer:{" "}
                          <strong>{frame.inference_ms.toFixed(1)} ms</strong> &bull; Source:{" "}
                          <code>{frame.source_kind}</code> &bull; {fmtTime(frame.updated_at_ms)}
                        </>
                      ) : (
                        <>
                          Provider: {cam.provider} &bull; Power: {cam.power_source} &bull; Zones:{" "}
                          {cam.zones.length}
                        </>
                      )}
                    </div>
                    {canWrite && (
                      <div className="inline-actions" style={{ marginTop: "0.6rem" }}>
                        {cam.provider === "ring_partner" && (
                          <button
                            type="button"
                            className="btn btn-primary btn-sm"
                            onClick={() =>
                              setLiveWhepCam(
                                isStreamingThis ? null : { id: cam.camera_id, name: cam.room_name }
                              )
                            }
                          >
                            {isStreamingThis ? "Close Live Stream" : "Live Stream (WebRTC)"}
                          </button>
                        )}
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          onClick={() => handleProbe(cam.camera_id)}
                          disabled={busy !== null}
                        >
                          {busy === `probe:${cam.camera_id}` ? "Probing..." : "Probe Snapshot"}
                        </button>
                        <Link
                          href={`/setup/zones?camera=${encodeURIComponent(cam.camera_id)}`}
                          className="btn btn-secondary btn-sm"
                        >
                          Zones ({cam.zones.length})
                        </Link>
                      </div>
                    )}
                  </article>
                );
              })}
            </div>
          )}
        </div>

        {/* Synthetic Drill Controls (Isolated from Real Cameras) */}
        {canWrite && (
          <div className="card">
            <div className="card-header-row">
              <h2>Synthetic Safety Drills (Isolated Sandbox)</h2>
              <span className="small-dim">
                Uses a synthetic test stick-figure &mdash; never overwrites real Ring cameras or calls 911
              </span>
            </div>
            <div className="inline-actions">
              {(data?.ring_accounts.length ?? 0) > 0 && (
                <button
                  type="button"
                  id="ing-sync-ring-btn"
                  className="btn btn-primary btn-sm"
                  onClick={handleSyncRing}
                  disabled={busy !== null}
                >
                  {busy === "ring-sync" ? "Syncing..." : "Sync Shared Ring Cameras"}
                </button>
              )}
              <button
                type="button"
                id="ing-walkthrough-btn"
                className="btn btn-secondary btn-sm"
                onClick={() => handleSimulation("walk_through")}
                disabled={busy !== null}
              >
                {busy === "walk_through" ? "Running..." : "Run Synthetic Walk-Through"}
              </button>
              <button
                type="button"
                id="ing-fall-drill-btn"
                className="btn btn-accent btn-sm"
                onClick={() => handleSimulation("fall_drill")}
                disabled={busy !== null}
              >
                {busy === "fall_drill" ? "Running..." : "Run Synthetic Fall Drill"}
              </button>
            </div>
            {drillFrames.length > 0 && drillFrames[0] && (
              <div className="small-dim" style={{ marginTop: "0.6rem" }}>
                Last sandbox drill: <code>{drillFrames[0].source_kind}</code> &bull; State:{" "}
                <strong>{drillFrames[0].camera_state}</strong> at{" "}
                {fmtTime(drillFrames[0].updated_at_ms)}
              </div>
            )}
          </div>
        )}

        {/* Vision Jobs & Telemetry Stream */}
        <div className="two-col-layout">
          <div className="card">
            <h2 style={{ marginTop: 0 }}>Recent Vision Queue Jobs</h2>
            {(data?.recent_jobs.length ?? 0) === 0 ? (
              <p className="muted" style={{ margin: 0 }}>
                No vision jobs queued yet.
              </p>
            ) : (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Time</th>
                      <th>Camera</th>
                      <th>Type</th>
                      <th>Status</th>
                      <th>Duration</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data?.recent_jobs.slice(0, 12).map((j) => (
                      <tr key={j.job_id}>
                        <td>{fmtTime(j.created_at_ms)}</td>
                        <td>
                          <code>{j.camera_id}</code>
                        </td>
                        <td>{j.job_type}</td>
                        <td>
                          <span className={stateBadge(j.status)}>{j.status}</span>
                          {j.last_error && (
                            <div className="small-dim" style={{ color: "#f87171" }}>
                              {j.last_error}
                            </div>
                          )}
                        </td>
                        <td>{j.duration_ms !== null ? `${j.duration_ms} ms` : "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="card">
            <h2 style={{ marginTop: 0 }}>ADR-005 Telemetry Stream</h2>
            {(data?.recent_telemetry.length ?? 0) === 0 ? (
              <p className="muted" style={{ margin: 0 }}>
                No telemetry events emitted yet.
              </p>
            ) : (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Time</th>
                      <th>Room</th>
                      <th>Event</th>
                      <th>State / Tier</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data?.recent_telemetry.slice(0, 12).map((t) => (
                      <tr key={t.event_id}>
                        <td>{fmtTime(t.timestamp_ms)}</td>
                        <td>{t.room_name}</td>
                        <td>
                          <code>{t.event_type}</code>
                        </td>
                        <td>
                          <span className={stateBadge(t.camera_state)}>{t.camera_state}</span>{" "}
                          {t.down_tier !== "NONE" && (
                            <span className="status-badge status-danger">{t.down_tier}</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>

        {/* Linked Ring Account & Webhook Dedupe Log */}
        <div className="two-col-layout">
          <div className="card">
            <h2 style={{ marginTop: 0 }}>Linked Ring OAuth Accounts</h2>
            {(data?.ring_accounts.length ?? 0) === 0 ? (
              <p className="muted" style={{ margin: 0 }}>
                No Ring account linked to this home yet. Link from the Ring app or click Connect
                Ring on Overview.
              </p>
            ) : (
              <ul className="clean-list">
                {data?.ring_accounts.map((r) => (
                  <li key={r.ring_account_id}>
                    <div className="card-header-row" style={{ marginBottom: "0.2rem" }}>
                      <code>{r.ring_account_id}</code>
                      <span className={stateBadge(r.auth_status)}>{r.auth_status}</span>
                    </div>
                    <div className="small-dim">
                      Mode: {r.linking_mode} &bull; Token v{r.token_version} &bull; Expires:{" "}
                      {new Date(r.expires_at_ms).toLocaleTimeString([], {
                        hour: "numeric",
                        minute: "2-digit",
                      })}
                    </div>
                    {r.last_error && (
                      <div className="small-dim" style={{ color: "#f87171" }}>
                        Last error: {r.last_error}
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="card">
            <h2 style={{ marginTop: 0 }}>Deduplicated Ring Webhooks</h2>
            {(data?.recent_webhooks.length ?? 0) === 0 ? (
              <p className="muted" style={{ margin: 0 }}>
                No Ring webhooks received for this home&apos;s cameras yet.
              </p>
            ) : (
              <ul className="clean-list">
                {data?.recent_webhooks.slice(0, 10).map((w) => (
                  <li key={w.request_id}>
                    <strong>{w.event_type}</strong> ({w.provider}) &bull;{" "}
                    <code>{w.camera_id ?? "—"}</code> &bull; {fmtTime(w.received_at_ms)}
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
