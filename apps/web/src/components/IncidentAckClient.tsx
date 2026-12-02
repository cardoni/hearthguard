"use client";

import { useEffect, useState } from "react";
import { AlertFramePlayer } from "@/components/AlertFramePlayer";
import {
  type AckAction,
  type IncidentAckView,
  fetchIncidentByToken,
  submitIncidentAck,
} from "@/lib/api";
import { formatDownTierLabel, formatIncidentStatusLabel } from "@/lib/humanize";

interface Props {
  token: string;
}

export function IncidentAckClient({ token }: Props) {
  const [incident, setIncident] = useState<IncidentAckView | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState<AckAction | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    fetchIncidentByToken(token)
      .then((data) => {
        if (!active) return;
        setIncident(data);
        setError(null);
      })
      .catch((err: unknown) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Failed to load alert.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [token]);

  async function handleAck(action: AckAction) {
    setSubmitting(action);
    setError(null);
    try {
      const updated = await submitIncidentAck(token, action);
      setIncident((prev) =>
        prev
          ? {
              ...prev,
              status: updated.status,
              ack_action: updated.ack_action,
              acked_by: updated.acked_by,
              acked_channel: updated.acked_channel,
              acked_at_ms: updated.acked_at_ms,
            }
          : prev
      );
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to record your response.");
    } finally {
      setSubmitting(null);
    }
  }

  if (loading) {
    return (
      <div className="container container-narrow main-content">
        <div className="card" role="status" aria-live="polite">
          Loading face-blurred alert details...
        </div>
      </div>
    );
  }

  if (error && !incident) {
    return (
      <div className="container container-narrow main-content">
        <div className="banner banner-danger" role="alert">
          <h1 style={{ marginTop: 0 }}>Unable to Open Alert</h1>
          <p style={{ marginBottom: 0 }}>{error}</p>
        </div>
      </div>
    );
  }

  if (!incident) return null;

  const isOpen = incident.status === "OPEN";
  const detectedAt = new Date(incident.created_at_ms).toLocaleTimeString([], {
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  });

  return (
    <div className="container container-narrow main-content">
      <section aria-labelledby="incident-heading">
        <div
          className={isOpen ? "card-urgent" : "card-reassurance"}
          role="status"
          aria-live="assertive"
        >
          <span className={`status-badge ${isOpen ? "status-danger" : "status-ok"}`}>
            {formatIncidentStatusLabel(incident.status)}
          </span>
          <h1 id="incident-heading" style={{ margin: "0.5rem 0 0.35rem" }}>
            {isOpen
              ? `Possible Fall in ${incident.room_name}`
              : `Alert Handled (${formatIncidentStatusLabel(incident.status)})`}
          </h1>
          <p className="muted" style={{ margin: 0 }}>
            <strong>{incident.resident_display_name}</strong> &bull; {detectedAt} &bull;{" "}
            {formatDownTierLabel(incident.down_tier)}
          </p>
          {!isOpen && incident.acked_by && (
            <p style={{ marginTop: "0.6rem", marginBottom: 0 }}>
              Handled by <strong>{incident.acked_by}</strong>. Calls and texts to other family
              members have stopped.
            </p>
          )}
        </div>

        {incident.stood_back_up_at_ms !== null && (
          <div className="banner banner-ok" role="status" aria-live="polite">
            <strong>Movement update:</strong> {incident.resident_display_name} appeared to stand
            back up at{" "}
            {new Date(incident.stood_back_up_at_ms).toLocaleTimeString([], {
              hour: "numeric",
              minute: "2-digit",
            })}
            . This alert stays open until a person confirms everything is okay.
          </div>
        )}

        {error && (
          <div className="banner banner-danger" role="alert">
            {error}
          </div>
        )}

        <div className="card">
          <h2 style={{ marginTop: 0 }}>1. Replay Face-Blurred Detection Frames</h2>
          <AlertFramePlayer
            framesB64={incident.blurred_frames_b64}
            frameMetadata={incident.frame_metadata}
            roomName={incident.room_name}
            downTier={incident.down_tier}
            detectionSummary={incident.detection_summary}
            createdAtMs={incident.created_at_ms}
          />
        </div>

        <div className="card">
          <h2 style={{ marginTop: 0 }}>2. Call Direct</h2>
          <div className="actions-grid two-col">
            {incident.resident_phone_e164 ? (
              <a
                href={`tel:${incident.resident_phone_e164}`}
                className="btn btn-primary btn-lg btn-pill"
                aria-label={`Call ${incident.resident_display_name}`}
              >
                Call {incident.resident_display_name}
              </a>
            ) : (
              <button type="button" className="btn btn-secondary btn-lg btn-pill" disabled>
                Resident Phone Not Set
              </button>
            )}
            <a
              href="tel:911"
              className="btn btn-danger btn-lg btn-pill"
              aria-label="Call 911 emergency services"
            >
              Call 911
            </a>
          </div>
        </div>

        <div className="card">
          <h2 style={{ marginTop: 0 }}>3. Confirm Response ({incident.viewer_contact_name})</h2>
          <p className="muted" style={{ marginTop: 0 }}>
            Tapping a button below stops phone calls and texts to the rest of your family call list.
          </p>
          <div className="actions-grid">
            <button
              type="button"
              className="btn btn-ok btn-lg btn-pill"
              disabled={!isOpen || submitting !== null}
              onClick={() => handleAck("i_have_got_it")}
            >
              {submitting === "i_have_got_it" ? "Saving..." : "I've Got It — Stop Calling Others"}
            </button>
            <button
              type="button"
              className="btn btn-danger btn-pill"
              disabled={!isOpen || submitting !== null}
              onClick={() => handleAck("called_911")}
            >
              {submitting === "called_911" ? "Saving..." : "I Called 911 Directly"}
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-pill"
              disabled={!isOpen || submitting !== null}
              onClick={() => handleAck("false_alarm")}
            >
              {submitting === "false_alarm"
                ? "Saving..."
                : "Dismiss as False Alarm (Improves Accuracy)"}
            </button>
          </div>
        </div>

        <div className="banner banner-warn" role="note">
          <strong>Important:</strong> {incident.disclaimer}
        </div>
      </section>
    </div>
  );
}
