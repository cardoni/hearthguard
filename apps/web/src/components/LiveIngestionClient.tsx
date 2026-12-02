"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { WhepLiveStreamPanel } from "@/components/WhepLiveStreamPanel";
import { useAuth } from "@/context/AuthContext";
import {
  type CameraSummary,
  type HomeCostTelemetry,
  type HomeLiveIngestionView,
  fetchHomeCameras,
  fetchHomeDashboard,
  fetchHomeLiveIngestion,
  probeHomeCameraNow,
  runHomeSimulation,
  scanHomeRingClips,
  syncHomeRingDevices,
} from "@/lib/api";

function stateBadge(state: string): string {
  if (state === "INCIDENT" || state === "DOWN_SUSPECTED" || state === "FAILED") {
    return "status-badge status-danger";
  }
  if (state === "ACTIVE" || state === "DONE" || state === "ONLINE" || state === "ANALYZED") {
    return "status-badge status-ok";
  }
  if (
    state === "WATCH" ||
    state === "PROCESSING" ||
    state === "PENDING" ||
    state === "ANALYZING" ||
    state === "NO_MEDIA"
  ) {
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
  const [costTelemetry, setCostTelemetry] = useState<HomeCostTelemetry | null>(null);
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
      const [ing, cams, dash] = await Promise.all([
        fetchHomeLiveIngestion(activeHomeId, accessToken),
        fetchHomeCameras(activeHomeId, accessToken),
        fetchHomeDashboard(activeHomeId, accessToken).catch(() => null),
      ]);
      setData(ing);
      setCameras(cams);
      if (dash) setCostTelemetry(dash.costTelemetry);
      setLastRefreshedMs(Date.now());
      setError(null);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to fetch live diagnostics.");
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
          ? `Synthetic Fall Drill completed (${res.status}) in isolated sandbox (${res.camera_id}). Open Safety Alerts to replay the captured face-blurred frames and test acknowledgment.`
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
            `No cloud snapshot returned yet for ${cameraId}. Click 'Live Stream (WebRTC)' on the camera card to wake it directly.`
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

  async function handleScanClips() {
    if (!activeHomeId || !accessToken) return;
    setBusy("scan-clips");
    setError(null);
    setNotice(null);
    try {
      const res = await scanHomeRingClips(activeHomeId, accessToken);
      if (res.new_clips_found === 0) {
        setNotice(
          "Ring clip scan complete — all recent clips are already marked ANALYZED (zero skipped or duplicated)."
        );
      } else {
        setNotice(
          `Found and analyzed ${res.new_clips_found} new Ring video clip(s); each chunk is now durably marked ANALYZED below.`
        );
      }
      await Promise.all([loadLiveState(), refreshSession()]);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to scan Ring clips.");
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
      pageTitle="System & Pipeline Diagnostics"
      pageDescription="Operator diagnostics for Ring webhooks, durable Postgres queue, CPU ONNX pose inference, WebRTC live inspection, and COGS metering."
    >
      <section aria-labelledby="ing-heading">
        <div className="page-header">
          <div>
            <span className="page-eyebrow">Operator &amp; Technical Tools</span>
            <h1 id="ing-heading">System &amp; Pipeline Diagnostics</h1>
            <p className="page-subtitle">
              Home: <strong>{activeHome?.display_name}</strong> (<code className="code-chip">{activeHomeId}</code>) &bull;
              Strictly video-only &bull; Last polled: <strong className="tabular-nums">{fmtTime(lastRefreshedMs)}</strong>
            </p>
          </div>
          <div className="inline-actions">
            <button
              type="button"
              id="ing-toggle-autopoll"
              className={`btn btn-sm btn-pill ${autoPoll ? "btn-ok" : "btn-secondary"}`}
              onClick={() => setAutoPoll((v) => !v)}
            >
              {autoPoll ? "Auto-Refresh: ON (2.5s)" : "Auto-Refresh: Paused"}
            </button>
            <button
              type="button"
              id="ing-manual-refresh"
              className="btn btn-secondary btn-sm btn-pill"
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
              <Link href="/incidents" style={{ fontWeight: 700, marginLeft: "0.5rem" }}>
                Open Safety Alerts &rarr;
              </Link>
            )}
          </div>
        )}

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

        {/* 4-Stage Pipeline Health Strip */}
        <div className="pipeline-flow" aria-label="Live pipeline stage counters">
          <div className="pipeline-step">
            <div className="pipeline-step-num">1. Ring Ingest</div>
            <div className="pipeline-step-title">
              {data?.ring_accounts.length
                ? `${data.ring_accounts.length} Linked Account`
                : "No Ring Link"}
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
              Engine: <code className="code-chip">{modelName}</code>
              <br />
              Heartbeat age:{" "}
              {visionWorker?.age_sec !== null && visionWorker?.age_sec !== undefined
                ? `${visionWorker.age_sec}s`
                : "Standby"}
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

        {/* Live Camera Inspector */}
        <div className="card">
          <div className="card-header-row">
            <h2>Synced Camera Feeds &amp; Pose Overlays ({cameras.length})</h2>
            <span className="small-dim">
              Video-only WebRTC WHEP &amp; snapshot inspection
            </span>
          </div>

          {cameras.length === 0 ? (
            <div className="frame-placeholder">
              <span>No cameras synced yet. Link Ring or run a Synthetic Drill below.</span>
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
                        <span>No frame captured yet</span>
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
                          <strong>{frame.inference_ms.toFixed(1)} ms</strong> &bull;{" "}
                          <code className="code-chip">{frame.source_kind}</code> &bull;{" "}
                          {fmtTime(frame.updated_at_ms)}
                        </>
                      ) : (
                        <>
                          Provider: {cam.provider} &bull; Power: {cam.power_source} &bull; Zones:{" "}
                          {cam.zones.length}
                        </>
                      )}
                    </div>
                    {canWrite && (
                      <div className="inline-actions" style={{ marginTop: "0.65rem" }}>
                        {cam.provider === "ring_partner" && (
                          <button
                            type="button"
                            className="btn btn-primary btn-sm btn-pill"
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
                          className="btn btn-secondary btn-sm btn-pill"
                          onClick={() => handleProbe(cam.camera_id)}
                          disabled={busy !== null}
                        >
                          {busy === `probe:${cam.camera_id}` ? "Probing..." : "Probe Snapshot"}
                        </button>
                        <Link
                          href={`/setup/zones?camera=${encodeURIComponent(cam.camera_id)}`}
                          className="btn btn-ghost btn-sm"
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

        {/* Synthetic Drills + Monthly COGS */}
        <div className="two-col-layout">
          {canWrite && (
            <div className="card">
              <h2 style={{ marginTop: 0 }}>Synthetic Safety Drills (Sandbox)</h2>
              <p className="small-dim" style={{ marginTop: 0 }}>
                Uses a synthetic test stick-figure &mdash; never overwrites real Ring cameras or
                calls 911.
              </p>
              <div className="inline-actions">
                {(data?.ring_accounts.length ?? 0) > 0 && (
                  <>
                    <button
                      type="button"
                      id="ing-sync-ring-btn"
                      className="btn btn-primary btn-sm btn-pill"
                      onClick={handleSyncRing}
                      disabled={busy !== null}
                    >
                      {busy === "ring-sync" ? "Syncing..." : "Sync Ring Cameras"}
                    </button>
                    <button
                      type="button"
                      id="ing-scan-clips-btn"
                      className="btn btn-ok btn-sm btn-pill"
                      onClick={handleScanClips}
                      disabled={busy !== null}
                    >
                      {busy === "scan-clips" ? "Scanning Clips..." : "Scan & Analyze New Ring Clips"}
                    </button>
                  </>
                )}
                <button
                  type="button"
                  id="ing-walkthrough-btn"
                  className="btn btn-secondary btn-sm btn-pill"
                  onClick={() => handleSimulation("walk_through")}
                  disabled={busy !== null}
                >
                  {busy === "walk_through" ? "Running..." : "Walk-Through Drill"}
                </button>
                <button
                  type="button"
                  id="ing-fall-drill-btn"
                  className="btn btn-accent btn-sm btn-pill"
                  onClick={() => handleSimulation("fall_drill")}
                  disabled={busy !== null}
                >
                  {busy === "fall_drill" ? "Running..." : "Fall Alert Drill"}
                </button>
              </div>
              {drillFrames.length > 0 && drillFrames[0] && (
                <div className="small-dim" style={{ marginTop: "0.7rem" }}>
                  Last sandbox drill: <code className="code-chip">{drillFrames[0].source_kind}</code>{" "}
                  &bull; {drillFrames[0].camera_state} at {fmtTime(drillFrames[0].updated_at_ms)}
                </div>
              )}
            </div>
          )}

          {costTelemetry && (
            <div className="card">
              <h2 style={{ marginTop: 0 }}>
                Monthly Compute &amp; COGS ({costTelemetry.billing_month})
              </h2>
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

        {/* Durable Analyzed Video Chunks & Ring Clips Ledger */}
        <div className="card">
          <div className="card-header-row">
            <div>
              <h2 style={{ margin: 0 }}>
                Analyzed Video Chunks &amp; Ring Clips (
                {data?.analyzed_chunk_counts?.ANALYZED ?? 0} Analyzed)
              </h2>
              <p className="small-dim" style={{ margin: "0.2rem 0 0" }}>
                Every incoming Ring clip, live RTSPS burst, snapshot, and WebRTC capture is
                deduplicated and durably marked <code className="code-chip">ANALYZED</code> once
                vision inference completes.
              </p>
            </div>
            {data?.analyzed_chunk_counts && (
              <div className="inline-actions">
                <span className="status-badge status-ok">
                  {data.analyzed_chunk_counts.ANALYZED} Analyzed
                </span>
                {(data.analyzed_chunk_counts.NO_MEDIA ?? 0) > 0 && (
                  <span className="status-badge status-warn">
                    {data.analyzed_chunk_counts.NO_MEDIA} No Media
                  </span>
                )}
                {(data.analyzed_chunk_counts.FAILED ?? 0) > 0 && (
                  <span className="status-badge status-danger">
                    {data.analyzed_chunk_counts.FAILED} Failed
                  </span>
                )}
              </div>
            )}
          </div>

          {(data?.recent_analyzed_chunks?.length ?? 0) === 0 ? (
            <p className="muted" style={{ marginBottom: 0 }}>
              No video chunks analyzed yet. Trigger motion on a linked Ring camera, click{" "}
              <strong>Scan &amp; Analyze New Ring Clips</strong>, or run a Synthetic Drill above.
            </p>
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Analyzed At</th>
                    <th>Camera</th>
                    <th>Source</th>
                    <th>Status</th>
                    <th>Frames / People</th>
                    <th>Detection Result</th>
                  </tr>
                </thead>
                <tbody>
                  {data?.recent_analyzed_chunks?.slice(0, 15).map((ch) => (
                    <tr key={ch.chunk_id}>
                      <td className="tabular-nums">
                        {fmtTime(ch.analyzed_at_ms ?? ch.created_at_ms)}
                      </td>
                      <td>
                        <code className="code-chip">{ch.camera_id}</code>
                      </td>
                      <td>
                        <code className="code-chip">{ch.source_kind}</code>
                      </td>
                      <td>
                        <span className={stateBadge(ch.status)}>{ch.status}</span>
                        {ch.incident_triggered && (
                          <div style={{ marginTop: "0.25rem" }}>
                            <Link href="/incidents" className="status-badge status-danger">
                              Alert &rarr; Replay
                            </Link>
                          </div>
                        )}
                      </td>
                      <td className="tabular-nums">
                        <strong>{ch.frames_analyzed}</strong> frames
                        <div className="small-dim">
                          {ch.frames_with_person} w/ person (max {ch.persons_detected_max})
                        </div>
                      </td>
                      <td style={{ maxWidth: "34ch" }}>
                        <div style={{ fontSize: "0.86rem" }}>
                          {ch.detection_summary || "—"}
                        </div>
                        {ch.avg_inference_ms > 0 && (
                          <div className="small-dim tabular-nums">
                            Avg infer: {ch.avg_inference_ms.toFixed(1)} ms/frame
                          </div>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {/* Queue & ADR-005 Telemetry Tables */}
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
                        <td className="tabular-nums">{fmtTime(j.created_at_ms)}</td>
                        <td>
                          <code className="code-chip">{j.camera_id}</code>
                        </td>
                        <td>{j.job_type}</td>
                        <td>
                          <span className={stateBadge(j.status)}>{j.status}</span>
                          {j.last_error && (
                            <div className="small-dim" style={{ color: "var(--danger)" }}>
                              {j.last_error}
                            </div>
                          )}
                        </td>
                        <td className="tabular-nums">
                          {j.duration_ms !== null ? `${j.duration_ms} ms` : "—"}
                        </td>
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
                      <th>State</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data?.recent_telemetry.slice(0, 12).map((t) => (
                      <tr key={t.event_id}>
                        <td className="tabular-nums">{fmtTime(t.timestamp_ms)}</td>
                        <td>{t.room_name}</td>
                        <td>
                          <code className="code-chip">{t.event_type}</code>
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
      </section>
    </AuthenticatedPageGate>
  );
}
