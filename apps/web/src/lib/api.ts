/** Typed API client for HearthGuard Incident Ack, Family Dashboard, and Zone Editor. */

export type AckAction = "i_have_got_it" | "false_alarm" | "called_911";

export type ZoneType =
  | "bed"
  | "couch_chair"
  | "exit_doorway"
  | "bathroom_door"
  | "entry_door";

export interface Point2D {
  x: number;
  y: number;
}

export interface ZonePolygon {
  zone_id: string;
  name: string;
  zone_type: ZoneType;
  points: Point2D[];
}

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

export interface CameraSummary {
  camera_id: string;
  room_name: string;
  provider: string;
  power_source: string;
  online_status: string;
  has_active_plan: boolean;
  motion_events_enabled: boolean;
  recording_access_enabled: boolean;
  zones: ZonePolygon[];
  warnings: string[];
}

export interface HomeStateSummary {
  home_id: string;
  occupancy_state: "HOME_OCCUPIED" | "AWAY" | "VISIT_ACTIVE" | string;
  last_known_room: string | null;
  last_human_activity_ms: number | null;
  manual_away_until_ms: number | null;
}

export interface CaregiverVisitSummary {
  visit_id: string;
  schedule_id: string | null;
  arrived_at_ms: number;
  departed_at_ms: number | null;
  duration_minutes: number | null;
  peak_concurrent_persons: number;
  status: string;
  notes: string | null;
}

export interface DailyDigestSummary {
  digest_id: string;
  local_date: string;
  summary_text: string;
  delivered_channels: string[];
  sent_at_ms: number;
}

export function getApiBaseUrl(): string {
  return (process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8080").replace(/\/+$/, "");
}

function adminHeaders(adminKey: string): HeadersInit {
  return {
    Authorization: `Bearer ${adminKey}`,
    "Content-Type": "application/json",
  };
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

export async function saveCameraZones(
  homeId: string,
  cameraId: string,
  zones: ZonePolygon[],
  adminKey: string
): Promise<{ zone_count: number }> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/cameras/${encodeURIComponent(cameraId)}/zones`,
    {
      method: "PUT",
      headers: adminHeaders(adminKey),
      body: JSON.stringify({ zones }),
    }
  );
  if (!res.ok) {
    throw new Error(`Failed to save zones (${res.status})`);
  }
  return (await res.json()) as { zone_count: number };
}

export async function setHomeAwayOverride(
  homeId: string,
  untilMs: number | null,
  adminKey: string
): Promise<HomeStateSummary> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/away`, {
    method: "POST",
    headers: adminHeaders(adminKey),
    body: JSON.stringify({ until_ms: untilMs }),
  });
  if (!res.ok) {
    throw new Error(`Failed to update Away mode (${res.status})`);
  }
  return (await res.json()) as HomeStateSummary;
}

export async function fetchHomeDashboard(
  homeId: string,
  adminKey: string
): Promise<{
  state: HomeStateSummary;
  cameras: CameraSummary[];
  visits: CaregiverVisitSummary[];
  digests: DailyDigestSummary[];
}> {
  const h = adminHeaders(adminKey);
  const enc = encodeURIComponent(homeId);
  const [stRes, camRes, visRes, digRes] = await Promise.all([
    fetch(`${getApiBaseUrl()}/v1/homes/${enc}/state`, { headers: h, cache: "no-store" }),
    fetch(`${getApiBaseUrl()}/v1/homes/${enc}/cameras`, { headers: h, cache: "no-store" }),
    fetch(`${getApiBaseUrl()}/v1/homes/${enc}/visits`, { headers: h, cache: "no-store" }),
    fetch(`${getApiBaseUrl()}/v1/homes/${enc}/digests`, { headers: h, cache: "no-store" }),
  ]);
  if (!stRes.ok || !camRes.ok || !visRes.ok || !digRes.ok) {
    throw new Error("Unauthorized or backend unreachable. Check Home ID and Admin API Key.");
  }
  const state = (await stRes.json()) as HomeStateSummary;
  const camerasJson = (await camRes.json()) as { cameras: CameraSummary[] };
  const visitsJson = (await visRes.json()) as { visits: CaregiverVisitSummary[] };
  const digestsJson = (await digRes.json()) as { digests: DailyDigestSummary[] };
  return {
    state,
    cameras: camerasJson.cameras,
    visits: visitsJson.visits,
    digests: digestsJson.digests,
  };
}
