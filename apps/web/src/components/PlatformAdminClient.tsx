"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { useAuth } from "@/context/AuthContext";
import {
  type AdminReprocessOverview,
  type ReprocessApplyMode,
  type ReprocessMode,
  type ReprocessRun,
  type ReprocessRunItem,
  cancelAdminReprocessRun,
  createAdminReprocessRun,
  fetchAdminReprocessOverview,
  fetchAdminReprocessRunDetail,
  fetchAdminReprocessRuns,
  promoteAdminReprocessRun,
} from "@/lib/api";

function isoDateOffset(daysOffset: number): string {
  const d = new Date();
  d.setDate(d.getDate() + daysOffset);
  const yyyy = d.getFullYear();
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  return `${yyyy}-${mm}-${dd}`;
}

function formatDelta(val: number | null | undefined, suffix = ""): string {
  if (val === null || val === undefined) return "—";
  if (val === 0) return `0${suffix}`;
  return `${val > 0 ? "+" : ""}${val}${suffix}`;
}

function statusBadgeClass(status: string): string {
  if (status === "PROMOTED" || status === "COMPLETED") return "badge badge-ok";
  if (status === "RUNNING" || status === "QUEUED" || status === "PENDING") return "badge badge-warn";
  if (status === "FAILED") return "badge badge-danger";
  return "badge badge-neutral";
}

function formatTimestamp(ms: number | null | undefined): string {
  if (!ms) return "—";
  return new Date(ms).toLocaleString();
}

export function PlatformAdminClient() {
  const { accessToken, principal } = useAuth();
  const [overview, setOverview] = useState<AdminReprocessOverview | null>(null);
  const [runs, setRuns] = useState<ReprocessRun[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [selectedRunDetail, setSelectedRunDetail] = useState<ReprocessRun | null>(null);
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [actionBusyId, setActionBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Launch form state (defaults: Today & Yesterday, full_vision, dry_run, respect VLM opt-in)
  const [dateStart, setDateStart] = useState<string>(() => isoDateOffset(-1));
  const [dateEnd, setDateEnd] = useState<string>(() => isoDateOffset(0));
  const [mode, setMode] = useState<ReprocessMode>("full_vision");
  const [applyMode, setApplyMode] = useState<ReprocessApplyMode>("dry_run");
  const [respectVlmOptIn, setRespectVlmOptIn] = useState<boolean>(true);
  const [allHomes, setAllHomes] = useState<boolean>(true);
  const [selectedHomeIds, setSelectedHomeIds] = useState<string[]>([]);

  const isOwner = Boolean(principal?.is_platform_owner);

  const loadData = useCallback(async () => {
    if (!accessToken || !isOwner) return;
    setLoading(true);
    try {
      const [ov, runList] = await Promise.all([
        fetchAdminReprocessOverview(accessToken),
        fetchAdminReprocessRuns(accessToken, 25),
      ]);
      setOverview(ov);
      setRuns(runList);
      setError(null);
      setSelectedRunId((prev) => prev ?? (runList[0]?.run_id ?? null));
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to load platform admin data.");
    } finally {
      setLoading(false);
    }
  }, [accessToken, isOwner]);

  const loadRunDetail = useCallback(
    async (runId: string) => {
      if (!accessToken || !isOwner) return;
      try {
        const detail = await fetchAdminReprocessRunDetail(runId, accessToken);
        setSelectedRunDetail(detail);
      } catch (err: unknown) {
        setError(err instanceof Error ? err.message : "Unable to load run diff details.");
      }
    },
    [accessToken, isOwner]
  );

  useEffect(() => {
    void loadData();
  }, [loadData]);

  useEffect(() => {
    if (selectedRunId) {
      void loadRunDetail(selectedRunId);
    } else {
      setSelectedRunDetail(null);
    }
  }, [selectedRunId, loadRunDetail]);

  const hasActiveRun = useMemo(
    () => runs.some((r) => r.status === "QUEUED" || r.status === "RUNNING"),
    [runs]
  );

  useEffect(() => {
    if (!hasActiveRun || !accessToken || !isOwner) return;
    const timer = window.setInterval(() => {
      void loadData();
      if (selectedRunId) {
        void loadRunDetail(selectedRunId);
      }
    }, 3000);
    return () => window.clearInterval(timer);
  }, [hasActiveRun, accessToken, isOwner, loadData, loadRunDetail, selectedRunId]);

  const toggleHomeSelection = (homeId: string) => {
    setSelectedHomeIds((prev) =>
      prev.includes(homeId) ? prev.filter((id) => id !== homeId) : [...prev, homeId]
    );
  };

  const handleLaunchRun = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!accessToken) return;
    if (!allHomes && selectedHomeIds.length === 0) {
      setError("Select at least one home or choose All Homes.");
      return;
    }
    setSubmitting(true);
    setError(null);
    setNotice(null);
    try {
      const created = await createAdminReprocessRun(
        {
          mode,
          apply_mode: applyMode,
          date_start: dateStart,
          date_end: dateEnd,
          home_ids: allHomes ? null : selectedHomeIds,
          respect_vlm_opt_in: respectVlmOptIn,
        },
        accessToken
      );
      setSelectedRunId(created.run_id);
      setSelectedRunDetail(created);
      setNotice(
        mode === "resummarize_only"
          ? `Re-summarize run finished (${created.status}). Review the before/after diff below.`
          : `Full vision reprocessing run queued (${created.items_total} home-day item${
              created.items_total === 1 ? "" : "s"
            }) at background priority.`
      );
      await loadData();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to launch reprocessing run.");
    } finally {
      setSubmitting(false);
    }
  };

  const handlePromote = async (runId: string) => {
    if (!accessToken) return;
    setActionBusyId(runId);
    setError(null);
    setNotice(null);
    try {
      const promoted = await promoteAdminReprocessRun(runId, accessToken);
      setSelectedRunDetail(promoted);
      setNotice(
        "Dry-run results promoted silently to live data (zero family SMS/voice/digest notifications sent)."
      );
      await loadData();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to promote dry-run.");
    } finally {
      setActionBusyId(null);
    }
  };

  const handleCancel = async (runId: string) => {
    if (!accessToken) return;
    setActionBusyId(runId);
    setError(null);
    setNotice(null);
    try {
      const cancelled = await cancelAdminReprocessRun(runId, accessToken);
      setSelectedRunDetail(cancelled);
      setNotice("Reprocessing run cancelled.");
      await loadData();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to cancel run.");
    } finally {
      setActionBusyId(null);
    }
  };

  return (
    <AuthenticatedPageGate
      pageTitle="Platform Owner Admin"
      pageDescription="System-wide video reprocessing, Dry-Run Diff inspection, and algorithm version management."
    >
      <div className="container page-content stack">
        {!isOwner ? (
          <div className="card">
            <h1 style={{ marginTop: 0 }}>Platform Owner Access Required</h1>
            <p className="text-muted">
              This dashboard is restricted exclusively to the verified platform owner account
              configured via <code>HEARTHGUARD_OWNER_ADMIN_EMAILS</code>.
            </p>
          </div>
        ) : (
          <>
            <div className="page-header-row">
              <div>
                <h1 style={{ marginBottom: "0.25rem" }}>Platform Admin &amp; Reprocessing</h1>
                <p className="text-muted" style={{ margin: 0 }}>
                  Re-classify Ring cloud clips and re-summarize platform telemetry after vision or
                  backend algorithm updates using safe Dry-Run Diff &rarr; Promote workflows.
                </p>
              </div>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => void loadData()}
                disabled={loading}
              >
                {loading ? "Refreshing..." : "Refresh"}
              </button>
            </div>

            {error && (
              <div className="alert-banner alert-danger" role="alert">
                {error}
              </div>
            )}
            {notice && (
              <div className="alert-banner alert-ok" role="status">
                {notice}
              </div>
            )}

            {/* 1. Version & Worker Overview */}
            {overview && (
              <section className="card">
                <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.75rem" }}>
                  <div>
                    <h2 style={{ margin: 0 }}>Runtime Versions &amp; Queue Health</h2>
                    <p className="text-muted" style={{ margin: "0.25rem 0 0" }}>
                      Live safety alerts (priority 0) always preempt background reprocessing jobs
                      (priority 100).
                    </p>
                  </div>
                  <span
                    className={
                      overview.worker_health.online ? "badge badge-ok" : "badge badge-warn"
                    }
                  >
                    Vision Worker:{" "}
                    {overview.worker_health.online
                      ? `Online (${overview.worker_health.age_sec ?? 0}s ago)`
                      : "Fallback / Standby"}
                  </span>
                </div>

                <div
                  className="metric-grid"
                  style={{
                    display: "grid",
                    gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))",
                    gap: "0.75rem",
                    marginTop: "1rem",
                  }}
                >
                  <div className="stat-tile">
                    <div className="text-muted" style={{ fontSize: "0.8rem" }}>
                      Active Vision Version
                    </div>
                    <div style={{ fontWeight: 700, fontSize: "1.05rem", marginTop: "0.2rem" }}>
                      {overview.vision_pipeline_version}
                    </div>
                    <div className="text-muted" style={{ fontSize: "0.75rem" }}>
                      Model: {overview.worker_health.model_name || "RTMDet-tiny + RTMPose-s"}
                    </div>
                  </div>
                  <div className="stat-tile">
                    <div className="text-muted" style={{ fontSize: "0.8rem" }}>
                      Active Summary Version
                    </div>
                    <div style={{ fontWeight: 700, fontSize: "1.05rem", marginTop: "0.2rem" }}>
                      {overview.summary_pipeline_version}
                    </div>
                    <div className="text-muted" style={{ fontSize: "0.75rem" }}>
                      Digests stale (2d): {overview.version_breakdown.digests_stale_count} /{" "}
                      {overview.version_breakdown.digests_last_2d_total}
                    </div>
                  </div>
                  <div className="stat-tile">
                    <div className="text-muted" style={{ fontSize: "0.8rem" }}>
                      Stale Clips (Last 2 Days)
                    </div>
                    <div style={{ fontWeight: 700, fontSize: "1.05rem", marginTop: "0.2rem" }}>
                      {overview.version_breakdown.chunks_stale_count} /{" "}
                      {overview.version_breakdown.chunks_last_2d_total}
                    </div>
                    <div className="text-muted" style={{ fontSize: "0.75rem" }}>
                      Homes tracked: {overview.homes.length}
                    </div>
                  </div>
                  <div className="stat-tile">
                    <div className="text-muted" style={{ fontSize: "0.8rem" }}>
                      Job Queue Depth
                    </div>
                    <div style={{ fontWeight: 700, fontSize: "1.05rem", marginTop: "0.2rem" }}>
                      {overview.queue_depth.live_pending} live &middot;{" "}
                      {overview.queue_depth.backfill_pending} backfill
                    </div>
                    <div className="text-muted" style={{ fontSize: "0.75rem" }}>
                      Processing now: {overview.queue_depth.processing}
                    </div>
                  </div>
                </div>
              </section>
            )}

            {/* 2. Launch Reprocess Run */}
            <section className="card">
              <h2 style={{ marginTop: 0 }}>Start System-Wide Reprocessing Run</h2>
              <div
                className="alert-banner"
                style={{
                  marginBottom: "1rem",
                  background: "var(--surface-subtle, rgba(37, 99, 235, 0.08))",
                  border: "1px solid var(--border-color, #d4d4d8)",
                }}
              >
                <strong>Safety &amp; Privacy Guardrails Active:</strong> Strictly video-only clip
                decode in memory (zero audio, zero raw video saved). Reprocessing runs silently —
                it <strong>never</strong> sends family SMS/voice alerts or resends nightly digests,
                and never deletes human-acknowledged incidents or audit logs.
              </div>

              <form onSubmit={(e) => void handleLaunchRun(e)} className="stack">
                {/* Date Presets */}
                <div>
                  <label style={{ display: "block", fontWeight: 600, marginBottom: "0.4rem" }}>
                    Target Date Window (Ring Cloud Clips)
                  </label>
                  <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap", marginBottom: "0.6rem" }}>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => {
                        setDateStart(isoDateOffset(-1));
                        setDateEnd(isoDateOffset(0));
                      }}
                    >
                      Today &amp; Yesterday (Default)
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => {
                        const t = isoDateOffset(0);
                        setDateStart(t);
                        setDateEnd(t);
                      }}
                    >
                      Today Only
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => {
                        const y = isoDateOffset(-1);
                        setDateStart(y);
                        setDateEnd(y);
                      }}
                    >
                      Yesterday Only
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => {
                        setDateStart(isoDateOffset(-2));
                        setDateEnd(isoDateOffset(0));
                      }}
                    >
                      Last 3 Days
                    </button>
                  </div>
                  <div className="row" style={{ gap: "0.75rem", flexWrap: "wrap" }}>
                    <label style={{ display: "flex", flexDirection: "column", gap: "0.25rem" }}>
                      <span className="text-muted" style={{ fontSize: "0.8rem" }}>
                        Start Date
                      </span>
                      <input
                        type="date"
                        value={dateStart}
                        onChange={(e) => setDateStart(e.target.value)}
                        required
                      />
                    </label>
                    <label style={{ display: "flex", flexDirection: "column", gap: "0.25rem" }}>
                      <span className="text-muted" style={{ fontSize: "0.8rem" }}>
                        End Date
                      </span>
                      <input
                        type="date"
                        value={dateEnd}
                        onChange={(e) => setDateEnd(e.target.value)}
                        required
                      />
                    </label>
                  </div>
                </div>

                {/* Mode & Apply Strategy */}
                <div
                  style={{
                    display: "grid",
                    gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))",
                    gap: "1rem",
                  }}
                >
                  <div>
                    <label style={{ display: "block", fontWeight: 600, marginBottom: "0.35rem" }}>
                      Reprocess Mode
                    </label>
                    <select
                      value={mode}
                      onChange={(e) => setMode(e.target.value as ReprocessMode)}
                      style={{ width: "100%" }}
                    >
                      <option value="full_vision">
                        Full Vision + Summary (Re-fetch Ring clips &rarr; ONNX Pose + Mobility + Digest)
                      </option>
                      <option value="resummarize_only">
                        Re-Summarize Only (Fast backend rules, visits &amp; digest over existing telemetry)
                      </option>
                    </select>
                  </div>

                  <div>
                    <label style={{ display: "block", fontWeight: 600, marginBottom: "0.35rem" }}>
                      Execution Strategy
                    </label>
                    <select
                      value={applyMode}
                      onChange={(e) => setApplyMode(e.target.value as ReprocessApplyMode)}
                      style={{ width: "100%" }}
                    >
                      <option value="dry_run">
                        Dry-Run Diff &rarr; Promote (Recommended: inspect before/after before applying)
                      </option>
                      <option value="commit">
                        Apply Immediately (Silent overwrite on completion, zero notifications)
                      </option>
                    </select>
                  </div>
                </div>

                {/* VLM Opt-in */}
                {mode === "full_vision" && (
                  <label className="row" style={{ gap: "0.5rem", alignItems: "center" }}>
                    <input
                      type="checkbox"
                      checked={respectVlmOptIn}
                      onChange={(e) => setRespectVlmOptIn(e.target.checked)}
                    />
                    <span>
                      Respect each home&apos;s existing VLM opt-in setting (face-blurred frames
                      only, per-home monthly cap enforced)
                    </span>
                  </label>
                )}

                {/* Scope */}
                <div>
                  <label className="row" style={{ gap: "0.5rem", alignItems: "center", fontWeight: 600 }}>
                    <input
                      type="checkbox"
                      checked={allHomes}
                      onChange={(e) => setAllHomes(e.target.checked)}
                    />
                    <span>All Platform Homes ({overview?.homes.length ?? 0})</span>
                  </label>

                  {!allHomes && overview && (
                    <div
                      style={{
                        marginTop: "0.6rem",
                        border: "1px solid var(--border-color, #e4e4e7)",
                        borderRadius: "10px",
                        padding: "0.75rem",
                        display: "grid",
                        gap: "0.5rem",
                      }}
                    >
                      {overview.homes.map((h) => (
                        <label
                          key={h.home_id}
                          className="row"
                          style={{ justifyContent: "space-between", gap: "0.5rem", flexWrap: "wrap" }}
                        >
                          <span className="row" style={{ gap: "0.5rem", alignItems: "center" }}>
                            <input
                              type="checkbox"
                              checked={selectedHomeIds.includes(h.home_id)}
                              onChange={() => toggleHomeSelection(h.home_id)}
                            />
                            <strong>{h.display_name}</strong>
                            <span className="text-muted" style={{ fontSize: "0.8rem" }}>
                              ({h.recording_camera_count}/{h.camera_count} Ring rec cams &middot;{" "}
                              {h.timezone})
                            </span>
                          </span>
                          <span className="row" style={{ gap: "0.4rem" }}>
                            {h.vlm_enabled && <span className="badge badge-warn">VLM Opt-In</span>}
                            <span className="badge badge-neutral">
                              {h.stale_chunks_last_2d} stale / {h.chunks_last_2d} clips
                            </span>
                          </span>
                        </label>
                      ))}
                    </div>
                  )}
                </div>

                <div>
                  <button type="submit" className="btn btn-primary" disabled={submitting}>
                    {submitting
                      ? "Starting Run..."
                      : applyMode === "dry_run"
                        ? "Launch Dry-Run Diff"
                        : "Launch & Apply Reprocess"}
                  </button>
                </div>
              </form>
            </section>

            {/* 3. Recent Runs & Selected Run Diff Inspector */}
            <section className="card">
              <h2 style={{ marginTop: 0 }}>Reprocessing Runs</h2>
              {runs.length === 0 ? (
                <p className="text-muted">No reprocessing runs yet. Launch a Dry-Run above.</p>
              ) : (
                <div style={{ overflowX: "auto" }}>
                  <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.9rem" }}>
                    <thead>
                      <tr style={{ textAlign: "left", borderBottom: "1px solid var(--border-color, #e4e4e7)" }}>
                        <th style={{ padding: "0.5rem" }}>Status</th>
                        <th style={{ padding: "0.5rem" }}>Mode</th>
                        <th style={{ padding: "0.5rem" }}>Dates</th>
                        <th style={{ padding: "0.5rem" }}>Progress</th>
                        <th style={{ padding: "0.5rem" }}>Clips / Frames</th>
                        <th style={{ padding: "0.5rem" }}>False Alarms Suppressed</th>
                        <th style={{ padding: "0.5rem" }}>Created</th>
                        <th style={{ padding: "0.5rem" }}>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {runs.map((r) => {
                        const isSelected = r.run_id === selectedRunId;
                        const priorFa = Number(r.summary_diff?.prior_false_alarms ?? 0);
                        const suppFa = Number(r.summary_diff?.suppressed_false_alarms ?? 0);
                        return (
                          <tr
                            key={r.run_id}
                            onClick={() => setSelectedRunId(r.run_id)}
                            style={{
                              cursor: "pointer",
                              borderBottom: "1px solid var(--border-color, #e4e4e7)",
                              background: isSelected
                                ? "var(--surface-subtle, rgba(37, 99, 235, 0.08))"
                                : "transparent",
                            }}
                          >
                            <td style={{ padding: "0.55rem 0.5rem" }}>
                              <span className={statusBadgeClass(r.status)}>{r.status}</span>
                            </td>
                            <td style={{ padding: "0.55rem 0.5rem" }}>
                              <div>{r.mode === "full_vision" ? "Full Vision" : "Re-Summarize"}</div>
                              <div className="text-muted" style={{ fontSize: "0.75rem" }}>
                                {r.apply_mode === "dry_run" ? "Dry-Run Diff" : "Direct Commit"}
                              </div>
                            </td>
                            <td style={{ padding: "0.55rem 0.5rem" }}>
                              {r.date_start} &rarr; {r.date_end}
                            </td>
                            <td style={{ padding: "0.55rem 0.5rem" }}>
                              {r.items_done}/{r.items_total} items
                              {r.items_failed > 0 && ` (${r.items_failed} failed)`}
                            </td>
                            <td style={{ padding: "0.55rem 0.5rem" }}>
                              {r.clips_processed}/{r.clips_found} clips &middot; {r.frames_analyzed}{" "}
                              frames
                            </td>
                            <td style={{ padding: "0.55rem 0.5rem" }}>
                              {priorFa > 0 ? `${suppFa}/${priorFa} suppressed` : "—"}
                            </td>
                            <td style={{ padding: "0.55rem 0.5rem" }}>
                              {formatTimestamp(r.created_at_ms)}
                            </td>
                            <td
                              style={{ padding: "0.55rem 0.5rem" }}
                              onClick={(e) => e.stopPropagation()}
                            >
                              <div className="row" style={{ gap: "0.4rem" }}>
                                {r.status === "COMPLETED" && (
                                  <button
                                    type="button"
                                    className="btn btn-primary btn-sm"
                                    disabled={actionBusyId === r.run_id}
                                    onClick={() => void handlePromote(r.run_id)}
                                  >
                                    {actionBusyId === r.run_id ? "Promoting..." : "Promote"}
                                  </button>
                                )}
                                {(r.status === "QUEUED" || r.status === "RUNNING") && (
                                  <button
                                    type="button"
                                    className="btn btn-secondary btn-sm"
                                    disabled={actionBusyId === r.run_id}
                                    onClick={() => void handleCancel(r.run_id)}
                                  >
                                    Cancel
                                  </button>
                                )}
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            {/* 4. Per-Home Before vs After Diff Inspector */}
            {selectedRunDetail && (
              <section className="card">
                <div
                  className="row"
                  style={{ justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.75rem" }}
                >
                  <div>
                    <h2 style={{ margin: 0 }}>
                      Run Diff Inspector{" "}
                      <span className={statusBadgeClass(selectedRunDetail.status)}>
                        {selectedRunDetail.status}
                      </span>
                    </h2>
                    <p className="text-muted" style={{ margin: "0.25rem 0 0", fontSize: "0.85rem" }}>
                      Target: {selectedRunDetail.target_vision_version} /{" "}
                      {selectedRunDetail.target_summary_version} &middot; Egress:{" "}
                      {selectedRunDetail.egress_mb.toFixed(2)} MB &middot; CPU:{" "}
                      {selectedRunDetail.inference_cpu_ms} ms &middot; VLM calls:{" "}
                      {selectedRunDetail.vlm_calls}
                    </p>
                  </div>
                  {selectedRunDetail.status === "COMPLETED" && (
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={actionBusyId === selectedRunDetail.run_id}
                      onClick={() => void handlePromote(selectedRunDetail.run_id)}
                    >
                      {actionBusyId === selectedRunDetail.run_id
                        ? "Promoting..."
                        : "Promote Dry-Run to Live Data"}
                    </button>
                  )}
                </div>

                <div className="stack" style={{ marginTop: "1rem" }}>
                  {(selectedRunDetail.items ?? []).map((item: ReprocessRunItem) => (
                    <div
                      key={item.item_id}
                      style={{
                        border: "1px solid var(--border-color, #e4e4e7)",
                        borderRadius: "12px",
                        padding: "1rem",
                      }}
                    >
                      <div
                        className="row"
                        style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.5rem" }}
                      >
                        <div>
                          <strong>
                            {item.home_display_name} &middot; {item.local_date}
                          </strong>
                          <span
                            className="text-muted"
                            style={{ marginLeft: "0.6rem", fontSize: "0.8rem" }}
                          >
                            {item.clips_processed}/{item.clips_found} clips processed
                            {item.clips_skipped_no_media > 0
                              ? ` (${item.clips_skipped_no_media} no media)`
                              : ""}
                            {item.vlm_opted_in ? ` · VLM opt-in (${item.vlm_calls} calls)` : " · CPU-only"}
                          </span>
                        </div>
                        <span className={statusBadgeClass(item.status)}>{item.status}</span>
                      </div>

                      {item.error_message && (
                        <p style={{ color: "var(--danger-color, #dc2626)", marginTop: "0.5rem" }}>
                          Error: {item.error_message}
                        </p>
                      )}

                      {item.before_metrics && item.after_metrics && item.status !== "PENDING" && (
                        <>
                          <div
                            style={{
                              display: "grid",
                              gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))",
                              gap: "0.5rem",
                              marginTop: "0.75rem",
                            }}
                          >
                            <div className="stat-tile">
                              <div className="text-muted" style={{ fontSize: "0.75rem" }}>
                                Active Events
                              </div>
                              <div>
                                {item.before_metrics.activity_event_count ?? 0} &rarr;{" "}
                                <strong>{item.after_metrics.activity_event_count ?? 0}</strong> (
                                {formatDelta(item.diff?.activity_event_delta)})
                              </div>
                            </div>
                            <div className="stat-tile">
                              <div className="text-muted" style={{ fontSize: "0.75rem" }}>
                                Overnight Trips
                              </div>
                              <div>
                                {item.before_metrics.overnight_trips ?? 0} &rarr;{" "}
                                <strong>{item.after_metrics.overnight_trips ?? 0}</strong> (
                                {formatDelta(item.diff?.overnight_trips_delta)})
                              </div>
                            </div>
                            <div className="stat-tile">
                              <div className="text-muted" style={{ fontSize: "0.75rem" }}>
                                Caregiver Visits
                              </div>
                              <div>
                                {item.before_metrics.visit_count ?? 0} &rarr;{" "}
                                <strong>{item.after_metrics.visit_count ?? 0}</strong> (
                                {formatDelta(item.diff?.visit_delta)})
                              </div>
                            </div>
                            <div className="stat-tile">
                              <div className="text-muted" style={{ fontSize: "0.75rem" }}>
                                Avg Gait Speed
                              </div>
                              <div>
                                {item.before_metrics.avg_gait_speed_m_s ?? "—"} &rarr;{" "}
                                <strong>{item.after_metrics.avg_gait_speed_m_s ?? "—"}</strong> m/s
                              </div>
                            </div>
                            <div className="stat-tile">
                              <div className="text-muted" style={{ fontSize: "0.75rem" }}>
                                Prior False Alarms
                              </div>
                              <div>
                                {item.diff?.prior_false_alarms
                                  ? `${item.diff.suppressed_false_alarms ?? 0}/${item.diff.prior_false_alarms} suppressed`
                                  : "None in window"}
                              </div>
                            </div>
                          </div>

                          <div
                            style={{
                              display: "grid",
                              gridTemplateColumns: "repeat(auto-fit, minmax(260px, 1fr))",
                              gap: "0.75rem",
                              marginTop: "0.85rem",
                            }}
                          >
                            <div
                              style={{
                                padding: "0.75rem",
                                borderRadius: "8px",
                                background: "var(--surface-subtle, rgba(0,0,0,0.03))",
                              }}
                            >
                              <div
                                className="text-muted"
                                style={{ fontSize: "0.75rem", fontWeight: 600, marginBottom: "0.3rem" }}
                              >
                                BEFORE — Daily Summary Narrative
                              </div>
                              <p style={{ margin: 0, fontSize: "0.88rem" }}>
                                {item.before_metrics.digest_narrative || "No prior summary."}
                              </p>
                            </div>
                            <div
                              style={{
                                padding: "0.75rem",
                                borderRadius: "8px",
                                background: "var(--surface-subtle, rgba(37, 99, 235, 0.06))",
                              }}
                            >
                              <div
                                className="text-muted"
                                style={{ fontSize: "0.75rem", fontWeight: 600, marginBottom: "0.3rem" }}
                              >
                                AFTER ({selectedRunDetail.target_vision_version}) — Daily Summary
                                Narrative{" "}
                                {item.diff?.narrative_changed ? (
                                  <span className="badge badge-warn">Changed</span>
                                ) : (
                                  <span className="badge badge-neutral">Unchanged</span>
                                )}
                              </div>
                              <p style={{ margin: 0, fontSize: "0.88rem" }}>
                                {item.after_metrics.digest_narrative || "No new summary."}
                              </p>
                            </div>
                          </div>
                        </>
                      )}
                    </div>
                  ))}
                </div>
              </section>
            )}
          </>
        )}
      </div>
    </AuthenticatedPageGate>
  );
}
