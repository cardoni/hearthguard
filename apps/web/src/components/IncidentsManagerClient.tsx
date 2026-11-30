"use client";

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
      setError(err instanceof Error ? err.message : "Failed to load incidents.");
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
        setError(err instanceof Error ? err.message : "Unable to load incident detail.");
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
      setError(err instanceof Error ? err.message : "Unable to submit acknowledgment.");
    } finally {
      setSubmitting(null);
    }
  }

  const currentFrame = detail?.blurred_frames_b64[frameIndex];

  return (
    <AuthenticatedPageGate
      pageTitle="Safety Incidents & Response"
      pageDescription="Inspect face-blurred incident frames, acknowledge open escalations, and review media privacy audit logs."
    >
      <section aria-labelledby="inc-page-heading">
        <div className="page-header">
          <div>
            <h1 id="inc-page-heading">Safety Incidents &amp; Response</h1>
            <p className="page-subtitle">
              Home: <strong>{activeHome?.display_name}</strong> &bull; General-wellness alerts never
              call 911 automatically
            </p>
          </div>
          <button
            type="button"
            id="inc-refresh-btn"
            className="btn btn-secondary btn-sm"
            onClick={loadList}
            disabled={loadingList}
          >
            {loadingList ? "Refreshing..." : "Refresh List"}
          </button>
        </div>

        {error && (
          <div className="banner banner-danger" role="alert">
            {error}
          </div>
        )}

        {incidents.length === 0 ? (
          <div className="card">
            <h2 style={{ marginTop: 0 }}>No Incidents Recorded</h2>
            <p className="muted" style={{ marginBottom: 0 }}>
              Zero fall or long-lie incidents have been triggered for this home. You can run a safe
              end-to-end <strong>Fall Drill</strong> anytime from the{" "}
              <a href="/ingestion" style={{ color: "#38bdf8" }}>
                Live Ingestion
              </a>{" "}
              tab to practice reviewing and acknowledging an alert.
            </p>
          </div>
        ) : (
          <div className="two-col-layout">
            <div className="card">
              <h2 style={{ marginTop: 0 }}>Incident History ({incidents.length})</h2>
              <ul className="clean-list">
                {incidents.map((inc) => {
                  const isSelected = inc.incident_id === selectedId;
                  return (
                    <li
                      key={inc.incident_id}
                      style={{
                        background: isSelected ? "#1e2d47" : "transparent",
                        padding: "0.75rem",
                        borderRadius: 8,
                        marginBottom: "0.35rem",
                      }}
                    >
                      <div className="card-header-row" style={{ marginBottom: "0.25rem" }}>
                        <strong>{inc.room_name}</strong>
                        <span className={statusClass(inc.status)}>{inc.status}</span>
                      </div>
                      <div className="small-dim">
                        Tier: <code>{inc.down_tier}</code> &bull;{" "}
                        {new Date(inc.created_at_ms).toLocaleString([], {
                          month: "short",
                          day: "numeric",
                          hour: "numeric",
                          minute: "2-digit",
                        })}
                      </div>
                      {inc.acked_by && (
                        <div className="small-dim">
                          Acked by {inc.acked_by} ({inc.ack_action})
                        </div>
                      )}
                      <div style={{ marginTop: "0.5rem" }}>
                        <button
                          type="button"
                          className={`btn btn-sm ${isSelected ? "btn-primary" : "btn-secondary"}`}
                          onClick={() => setSelectedId(inc.incident_id)}
                        >
                          {isSelected ? "Viewing Details" : "Inspect Frames & Respond"}
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            </div>

            <div className="card">
              {loadingDetail ? (
                <p className="muted">Loading face-blurred frames...</p>
              ) : detail ? (
                <>
                  <div className="card-header-row">
                    <h2>{detail.room_name}</h2>
                    <span className={statusClass(detail.status)}>{detail.status}</span>
                  </div>

                  <div className="banner banner-warn" role="note">
                    <strong>Not 911:</strong> {detail.disclaimer}
                  </div>

                  {detail.stood_back_up_at_ms !== null && (
                    <div className="banner banner-ok">
                      <strong>Movement update:</strong> Resident appeared to stand back up at{" "}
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
                        alt={`Face-blurred incident snapshot in ${detail.room_name}`}
                      />
                      {detail.blurred_frames_b64.length > 1 && (
                        <div className="actions-grid two-col">
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            disabled={frameIndex === 0}
                            onClick={() => setFrameIndex((i) => Math.max(0, i - 1))}
                          >
                            Previous ({frameIndex + 1}/{detail.blurred_frames_b64.length})
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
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
                      <span>No face-blurred frame attached (or 30-day retention expired).</span>
                    </div>
                  )}

                  {canWrite && (
                    <div className="actions-grid" style={{ marginTop: "1rem" }}>
                      <button
                        type="button"
                        id="inc-ack-got-it"
                        className="btn btn-primary"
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
                          className="btn btn-secondary"
                          disabled={submitting !== null}
                          onClick={() => handleAck("false_alarm")}
                        >
                          False Alarm
                        </button>
                        <button
                          type="button"
                          id="inc-ack-called-911"
                          className="btn btn-danger"
                          disabled={submitting !== null}
                          onClick={() => handleAck("called_911")}
                        >
                          I Called 911 Directly
                        </button>
                      </div>
                    </div>
                  )}

                  <div style={{ marginTop: "1.25rem" }}>
                    <h3>Privacy Media Access Audit Log ({auditLog.length})</h3>
                    <ul className="clean-list">
                      {auditLog.slice(-6).map((entry) => (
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
                  </div>
                </>
              ) : (
                <p className="muted">Select an incident on the left to inspect frames.</p>
              )}
            </div>
          </div>
        )}
      </section>
    </AuthenticatedPageGate>
  );
}
