"use client";

import { useEffect, useState } from "react";
import {
  type AckAction,
  type IncidentAckView,
  fetchIncidentByToken,
  submitIncidentAck,
} from "@/lib/api";

interface Props {
  token: string;
}

export function IncidentAckClient({ token }: Props) {
  const [incident, setIncident] = useState<IncidentAckView | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState<AckAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [frameIndex, setFrameIndex] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    fetchIncidentByToken(token)
      .then((data) => {
        if (!active) return;
        setIncident(data);
        setFrameIndex(Math.max(0, data.blurred_frames_b64.length - 1));
        setError(null);
      })
      .catch((err: unknown) => {
        if (!active) return;
        setError(err instanceof Error ? err.message : "Failed to load incident.");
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
      setError(err instanceof Error ? err.message : "Failed to submit response.");
    } finally {
      setSubmitting(null);
    }
  }

  if (loading) {
    return (
      <div className="card" role="status" aria-live="polite">
        Loading incident details...
      </div>
    );
  }

  if (error && !incident) {
    return (
      <div className="banner banner-danger" role="alert">
        <h1>Unable to Open Alert</h1>
        <p>{error}</p>
      </div>
    );
  }

  if (!incident) {
    return null;
  }

  const isOpen = incident.status === "OPEN";
  const detectedAt = new Date(incident.created_at_ms).toLocaleTimeString([], {
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  });
  const currentFrame = incident.blurred_frames_b64[frameIndex];

  return (
    <section aria-labelledby="incident-heading">
      <div
        className={`banner ${isOpen ? "banner-danger" : "banner-ok"}`}
        role="status"
        aria-live="assertive"
      >
        <h1 id="incident-heading" style={{ marginTop: 0, marginBottom: "0.35rem" }}>
          {isOpen
            ? `Possible Fall in ${incident.room_name}`
            : `Alert Resolved (${incident.status})`}
        </h1>
        <p style={{ margin: 0 }}>
          Resident: <strong>{incident.resident_display_name}</strong> &bull; Detected at{" "}
          <strong>{detectedAt}</strong> &bull; Signal: <code>{incident.down_tier}</code>
        </p>
        {!isOpen && incident.acked_by && (
          <p style={{ marginTop: "0.5rem", marginBottom: 0 }}>
            Acknowledged by <strong>{incident.acked_by}</strong> ({incident.ack_action}) via{" "}
            {incident.acked_channel}. Escalation has stopped.
          </p>
        )}
      </div>

      {incident.stood_back_up_at_ms !== null && (
        <div className="banner banner-warn" role="status" aria-live="polite">
          <strong>Movement update:</strong> {incident.resident_display_name} appeared to stand back
          up at{" "}
          {new Date(incident.stood_back_up_at_ms).toLocaleTimeString([], {
            hour: "numeric",
            minute: "2-digit",
          })}
          . This alert stays open until a person confirms they are okay.
        </div>
      )}

      <div className="banner banner-warn" role="note">
        <strong>Not an emergency dispatcher:</strong> {incident.disclaimer}
      </div>

      {error && (
        <div className="banner banner-danger" role="alert">
          {error}
        </div>
      )}

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Face-Blurred Incident Frame</h2>
        {currentFrame ? (
          <>
            <img
              className="frame-img"
              src={`data:image/jpeg;base64,${currentFrame}`}
              alt={`Face-blurred camera snapshot from ${incident.room_name} at ${detectedAt}`}
            />
            {incident.blurred_frames_b64.length > 1 && (
              <div className="actions-grid two-col" style={{ marginTop: "0.75rem" }}>
                <button
                  type="button"
                  className="btn btn-secondary"
                  disabled={frameIndex === 0}
                  onClick={() => setFrameIndex((i) => Math.max(0, i - 1))}
                >
                  Previous Frame ({frameIndex + 1}/{incident.blurred_frames_b64.length})
                </button>
                <button
                  type="button"
                  className="btn btn-secondary"
                  disabled={frameIndex >= incident.blurred_frames_b64.length - 1}
                  onClick={() =>
                    setFrameIndex((i) => Math.min(incident.blurred_frames_b64.length - 1, i + 1))
                  }
                >
                  Next Frame
                </button>
              </div>
            )}
          </>
        ) : (
          <p className="muted">No stored snapshot attached (or retention period expired).</p>
        )}
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>1. Call Direct</h2>
        <div className="actions-grid two-col">
          {incident.resident_phone_e164 ? (
            <a
              href={`tel:${incident.resident_phone_e164}`}
              className="btn btn-primary"
              aria-label={`Call ${incident.resident_display_name}`}
            >
              Call {incident.resident_display_name}
            </a>
          ) : (
            <button type="button" className="btn btn-secondary" disabled>
              Resident Phone Not Set
            </button>
          )}
          <a href="tel:911" className="btn btn-danger" aria-label="Call 911 emergency services">
            Call 911
          </a>
        </div>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>2. Stop Escalation ({incident.viewer_contact_name})</h2>
        <p className="muted">
          Tapping a button below stops phone calls and texts to the rest of the contact list.
        </p>
        <div className="actions-grid">
          <button
            type="button"
            className="btn btn-ok"
            disabled={!isOpen || submitting !== null}
            onClick={() => handleAck("i_have_got_it")}
          >
            {submitting === "i_have_got_it" ? "Saving..." : "I've Got It (Acknowledge)"}
          </button>
          <button
            type="button"
            className="btn btn-danger"
            disabled={!isOpen || submitting !== null}
            onClick={() => handleAck("called_911")}
          >
            {submitting === "called_911" ? "Saving..." : "I Called 911"}
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            disabled={!isOpen || submitting !== null}
            onClick={() => handleAck("false_alarm")}
          >
            {submitting === "false_alarm"
              ? "Saving..."
              : "False Alarm (Improves Future Detection)"}
          </button>
        </div>
      </div>
    </section>
  );
}
