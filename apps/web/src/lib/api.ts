/** Typed API client for HearthGuard POST-only signed incident acknowledgment. */

export type AckAction = "i_have_got_it" | "false_alarm" | "called_911";

export interface IncidentAckView {
  incident_id: string;
  room_name: string;
  down_tier: string;
  status: "OPEN" | "ACKED" | "FALSE_ALARM" | "CALLED_911" | "RESOLVED" | string;
  resident_display_name: string;
  resident_phone_e164: string | null;
  stood_back_up_at_ms: number | null;
  ack_action: AckAction | null;
  acked_by: string | null;
  acked_channel: string | null;
  acked_at_ms: number | null;
  blurred_frames_b64: string[];
  created_at_ms: number;
  disclaimer: string;
  viewer_contact_name: string;
}

export interface AckSubmitResponse {
  incident_id: string;
  status: string;
  ack_action: AckAction | null;
  acked_by: string | null;
  acked_channel: string | null;
  acked_at_ms: number | null;
}

export function getApiBaseUrl(): string {
  return (process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8080").replace(/\/+$/, "");
}

/** Read-only GET fetch (never mutates state; safe against SMS link previews). */
export async function fetchIncidentByToken(token: string): Promise<IncidentAckView> {
  const res = await fetch(`${getApiBaseUrl()}/ack/${encodeURIComponent(token)}`, {
    method: "GET",
    cache: "no-store",
  });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(res.status === 401 ? "This alert link has expired or is invalid." : detail);
  }
  return (await res.json()) as IncidentAckView;
}

/** Explicit POST mutation to acknowledge an incident and halt escalation immediately. */
export async function submitIncidentAck(
  token: string,
  action: AckAction
): Promise<AckSubmitResponse> {
  const res = await fetch(`${getApiBaseUrl()}/ack/${encodeURIComponent(token)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action }),
  });
  if (!res.ok) {
    const detail = await res.text();
    throw new Error(detail || "Unable to submit acknowledgment.");
  }
  return (await res.json()) as AckSubmitResponse;
}
