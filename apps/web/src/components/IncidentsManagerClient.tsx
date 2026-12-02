"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { useAuth } from "@/context/AuthContext";
import {
  type AckAction,
  type IncidentAckView,
  type IncidentListItem,
  type MediaAuditEntry,
  ackHomeIncident,
  fetchHomeIncidentDetail,
  fetchHomeIncidents,
  fetchIncidentAuditLog,
} from "@/lib/api";
import { formatDownTierLabel, formatIncidentStatusLabel } from "@/lib/humanize";

function statusClass(status: string): string {
  if (status === "OPEN") return "status-badge status-danger";
  if (status === "CALLED_911") return "status-badge status-warn";
  return "status-badge status-ok";
}

export function IncidentsManagerClient() {
  const { activeHomeId, activeHome, accessToken, principal, refreshSession } = useAuth();
  const [incidents, setIncidents] = useState<IncidentListItem[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<IncidentAckView | null>(null);
  const [auditLog, setAuditLog] = useState<MediaAuditEntry[]>([]);
  const [frameIndex, setFrameIndex] = useState(0);
  const [loadingList, setLoadingList] = useState(false);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [submitting, setSubmitting] = useState<AckAction | null>(null);
  const [error, setError] = useState<string | null>(null);

  const canWrite = Boolean(principal?.can_write);

  const loadList = useCallback(async () => {
    if (!activeHomeId || !accessToken) return;
    setLoadingList(true);
    try {
      const list = await fetchHomeIncidents(activeHomeId, accessToken);
      setIncidents(list);
      setSelectedId((prev) => {
        if (prev && list.some((i) => i.incident_id === prev)) return prev;
        let queryId: string | null = null;
        if (typeof window !== "undefined") {
          queryId = new URLSearchParams(window.location.search).get("id");
        }
        if (queryId && list.some((i) => i.incident_id === queryId)) return queryId;
        const firstOpen = list.find((i) => i.status === "OPEN");
        return (firstOpen ?? list[0])?.incident_id ?? null;
      });
      setError(null);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to load safety alerts.");
    } finally {
      setLoadingList(false);
    }
  }, [activeHomeId, accessToken]);

  useEffect(() => {
    void loadList();
  }, [loadList]);

  useEffect(() => {
    if (!activeHomeId || !accessToken || !selectedId) {
      setDetail(null);
      setAuditLog([]);
      return;
    }
    let active = true;
    setLoadingDetail(true);
    Promise.all([
      fetchHomeIncidentDetail(activeHomeId, selectedId, accessToken),
      fetchIncidentAuditLog(activeHomeId, selectedId, accessToken),
    ])
      .then(([d, audit]) => {
        if (!active) return;
        setDetail(d);
        setAuditLog(audit);
        setFrameIndex(Math.max(0, d.blurred_frames_b64.length - 1));
      })
      .catch((err: unknown) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Unable to load alert detail.");
      })
      .finally(() => {
        if (active) setLoadingDetail(false);
      });
    return () => {
      active = false;
    };
  }, [activeHomeId, accessToken, selectedId]);

  async function handleAck(action: AckAction) {
    if (!activeHomeId || !accessToken || !selectedId) return;
    setSubmitting(action);
    setError(null);
    try {
      await ackHomeIncident(activeHomeId, selectedId, action, accessToken);
      const [updatedDetail, updatedAudit] = await Promise.all([
        fetchHomeIncidentDetail(activeHomeId, selectedId, accessToken),
        fetchIncidentAuditLog(activeHomeId, selectedId, accessToken),
      ]);
      setDetail(updatedDetail);
      setAuditLog(updatedAudit);
      await Promise.all([loadList(), refreshSession()]);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to record response.");
    } finally {
      setSubmitting(null);
    }
  }

  const currentFrame = detail?.blurred_frames_b64[frameIndex];

  return (
    <AuthenticatedPageGate
      pageTitle="Safety Alerts & Response"
      pageDescription="Review face-blurred snapshots, stop escalation once handled, and inspect the privacy audit log."
    >
      <section aria-labelledby="inc-page-heading">
        <div className="page-header">
          <div>
            <span className="page-eyebrow">Family Response</span>
            <h1 id="inc-page-heading">Safety Alerts</h1>
            <p className="page-subtitle">
              <strong>{activeHome?.display_name}</strong> &bull; General-wellness alerts reach your
              family ladder and never call 911 automatically.
            </p>
          </div>
          <button
            type="button"
            id="inc-refresh-btn"
            className="btn btn-secondary btn-sm btn-pill"
            onClick={loadList}
            disabled={loadingList}
          >
            {loadingList ? "Refreshing..." : "Refresh"}
          </button>
        </div>

        {error && (
          <div className="banner banner-danger" role="alert">
            {error}
          </div>
        )}

        {incidents.length === 0 ? (
          <div className="card-reassurance">
            <span className="status-badge status-ok" style={{ marginBottom: "0.55rem" }}>
              All clear
            </span>
            <h2 style={{ marginTop: 0 }}>No safety alerts recorded</h2>
            <p className="muted" style={{ marginBottom: "1rem", maxWidth: "58ch" }}>
              Zero fall or long-lie alerts have been triggered for this home. You can practice the
              full alert-and-response flow safely anytime using the{" "}
              <Link href="/ingestion">Synthetic Fall Drill in System Diagnostics</Link>.
            </p>
          </div>
        ) : (
          <div className="two-col-layout two-col-asymmetric">
            <div className="card">
              <h2 style={{ marginTop: 0 }}>Alert History ({incidents.length})</h2>
              <ul className="clean-list">
                {incidents.map((inc) => {
                  const isSelected = inc.incident_id === selectedId;
                  return (
                    <li
                      key={inc.incident_id}
                      style={{
                        background: isSelected ? "var(--brand-terracotta-soft)" : "transparent",
                        border: isSelected
                          ? "1px solid var(--brand-terracotta-border)"
                          : "1px solid transparent",
                        padding: "0.85rem",
                        borderRadius: 12,
                        marginBottom: "0.45rem",
                      }}
                    >
                      <div className="card-header-row" style={{ marginBottom: "0.25rem" }}>
                        <strong>{inc.room_name}</strong>
                        <span className={statusClass(inc.status)}>
                          {formatIncidentStatusLabel(inc.status)}
                        </span>
                      </div>
                      <div className="small-dim">
                        {formatDownTierLabel(inc.down_tier)} &bull;{" "}
                        {new Date(inc.created_at_ms).toLocaleString([], {
                          month: "short",
                          day: "numeric",
                          hour: "numeric",
                          minute: "2-digit",
                        })}
                      </div>
                      {inc.acked_by && (
                        <div className="small-dim">Handled by {inc.acked_by}</div>
                      )}
                      <div style={{ marginTop: "0.6rem" }}>
                        <button
                          type="button"
                          className={`btn btn-sm btn-pill ${
                            isSelected ? "btn-primary" : "btn-secondary"
                          }`}
                          onClick={() => setSelectedId(inc.incident_id)}
                        >
                          {isSelected ? "Viewing Moment" : "Review Moment"}
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            </div>

            <div className="card-elevated">
              {loadingDetail ? (
                <p className="muted">Loading face-blurred frames...</p>
              ) : detail ? (
                <>
                  <div className="card-header-row">
                    <div>
                      <span className="small-dim">{formatDownTierLabel(detail.down_tier)}</span>
                      <h2 style={{ margin: 0 }}>{detail.room_name}</h2>
                    </div>
                    <span className={statusClass(detail.status)}>
                      {formatIncidentStatusLabel(detail.status)}
                    </span>
                  </div>

                  {detail.stood_back_up_at_ms !== null && (
                    <div className="banner banner-ok">
                      <strong>Movement update:</strong> Appeared to stand back up at{" "}
                      {new Date(detail.stood_back_up_at_ms).toLocaleTimeString([], {
                        hour: "numeric",
                        minute: "2-digit",
                      })}
                      .
                    </div>
                  )}

                  {currentFrame ? (
                    <div>
                      <img
                        className="frame-img"
                        src={`data:image/jpeg;base64,${currentFrame}`}
                        alt={`Face-blurred safety alert snapshot in ${detail.room_name}`}
                      />
                      {detail.blurred_frames_b64.length > 1 && (
                        <div className="actions-grid two-col">
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm btn-pill"
                            disabled={frameIndex === 0}
                            onClick={() => setFrameIndex((i) => Math.max(0, i - 1))}
                          >
                            Previous ({frameIndex + 1}/{detail.blurred_frames_b64.length})
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm btn-pill"
                            disabled={frameIndex >= detail.blurred_frames_b64.length - 1}
                            onClick={() =>
                              setFrameIndex((i) =>
                                Math.min(detail.blurred_frames_b64.length - 1, i + 1)
                              )
                            }
                          >
                            Next Frame
                          </button>
                        </div>
                      )}
                    </div>
                  ) : (
                    <div className="frame-placeholder">
                      <span>No face-blurred frame attached (or retention period expired).</span>
                    </div>
                  )}

                  {canWrite && (
                    <div className="actions-grid" style={{ marginTop: "1.1rem" }}>
                      <button
                        type="button"
                        id="inc-ack-got-it"
                        className="btn btn-ok btn-pill"
                        disabled={submitting !== null}
                        onClick={() => handleAck("i_have_got_it")}
                      >
                        {submitting === "i_have_got_it"
                          ? "Recording..."
                          : "I've Got It — Stop Escalation"}
                      </button>
                      <div className="actions-grid two-col" style={{ marginTop: 0 }}>
                        <button
                          type="button"
                          id="inc-ack-false-alarm"
                          className="btn btn-secondary btn-pill"
                          disabled={submitting !== null}
                          onClick={() => handleAck("false_alarm")}
                        >
                          Dismiss (False Alarm)
                        </button>
                        <button
                          type="button"
                          id="inc-ack-called-911"
                          className="btn btn-danger btn-pill"
                          disabled={submitting !== null}
                          onClick={() => handleAck("called_911")}
                        >
                          I Called 911 Directly
                        </button>
                      </div>
                    </div>
                  )}

                  <div className="banner banner-warn" role="note" style={{ marginTop: "1rem" }}>
                    <strong>Not 911:</strong> {detail.disclaimer}
                  </div>

                  <details style={{ marginTop: "0.75rem" }}>
                    <summary style={{ cursor: "pointer", fontWeight: 600, fontSize: "0.92rem" }}>
                      Privacy Media Access Audit Log ({auditLog.length})
                    </summary>
                    <ul className="clean-list" style={{ marginTop: "0.5rem" }}>
                      {auditLog.slice(-8).map((entry) => (
                        <li key={entry.audit_id} className="small-dim">
                          <strong>{entry.actor}</strong> &bull; {entry.action} via {entry.channel}{" "}
                          &bull;{" "}
                          {new Date(entry.viewed_at_ms).toLocaleTimeString([], {
                            hour: "numeric",
                            minute: "2-digit",
                            second: "2-digit",
                          })}
                        </li>
                      ))}
                    </ul>
                  </details>
                </>
              ) : (
                <p className="muted">Select an alert on the left to inspect frames.</p>
              )}
            </div>
          </div>
        )}
      </section>
    </AuthenticatedPageGate>
  );
}
