/** Typed API client for HearthGuard PWA, Live Ingestion Inspector, Incident Response, and Setup. */

export type AckAction = "i_have_got_it" | "false_alarm" | "called_911";

export type ZoneType =
  | "bed"
  | "couch_chair"
  | "seating"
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

export interface SessionPrincipal {
  role: "super_admin" | "org_admin" | "family_admin" | "family_viewer" | string;
  org_id: string | null;
  home_id: string | null;
  label: string;
  email?: string | null;
  auth_provider?: string | null;
  can_write: boolean;
  is_platform_owner?: boolean;
}

export interface SessionHomeSummary {
  home_id: string;
  org_id: string;
  display_name: string;
  timezone: string;
  camera_count: number;
  ring_linked: boolean;
  open_incident_count: number;
  occupancy_state: string;
}

export interface AuthSessionResponse {
  principal: SessionPrincipal;
  homes: SessionHomeSummary[];
}

export interface IncidentFrameMeta {
  timestamp_ms?: number;
  offset_sec?: number;
  phase?: "before_alert" | "descent_detected" | "on_floor" | "alert_confirmed" | "stood_back_up" | string;
  caption?: string;
  camera_state?: string;
  down_tier?: string;
  person_count?: number;
  torso_angle_deg?: number;
  bbox?: {
    x1: number;
    y1: number;
    x2: number;
    y2: number;
  };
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
  frame_metadata?: IncidentFrameMeta[];
  detection_summary?: string;
  created_at_ms: number;
  disclaimer: string;
  viewer_contact_name: string;
}

export interface IncidentListItem {
  incident_id: string;
  camera_id: string;
  room_name: string;
  down_tier: string;
  status: string;
  stood_back_up_at_ms: number | null;
  ack_action: AckAction | null;
  acked_by: string | null;
  acked_channel: string | null;
  frame_count?: number;
  created_at_ms: number;
}

export interface MediaAuditEntry {
  audit_id: string;
  actor: string;
  action: string;
  channel: string;
  viewed_at_ms: number;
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

export interface ActivityAlertSummary {
  alert_id: string;
  rule_type: string;
  severity: string;
  message: string;
  sent_at_ms: number;
}

export interface DailyDigestSummary {
  digest_id: string;
  local_date: string;
  summary_text: string;
  narrative_text?: string | null;
  metrics?: Record<string, unknown>;
  delivered_channels?: string[];
  sent_at_ms: number;
  notified_at_ms?: number | null;
  newly_generated?: boolean;
}

export interface HomeEntitlementSummary {
  home_id: string;
  allowed: boolean;
  billing_provider: string;
  plan_tier: string;
  entitlement_status: string;
  max_cameras: number;
  monthly_price_cents: number;
  reason: string;
}

export interface HomeCostTelemetry {
  home_id: string;
  org_id: string;
  billing_month: string;
  inference_frames: number;
  inference_cpu_ms: number;
  rtsps_egress_mb: number;
  snapshot_fetches: number;
  sms_segments: number;
  voice_minutes: number;
  vlm_calls: number;
  compute_usd: number;
  egress_usd: number;
  messaging_usd: number;
  vlm_usd: number;
  total_estimated_usd: number;
  target_monthly_cogs_usd: number;
  within_budget: boolean;
  budget_utilization_pct: number;
}

export interface LiveCameraFrame {
  camera_id: string;
  camera_state: string;
  person_count: number;
  inference_ms: number;
  source_kind: string;
  overlay_jpeg_b64: string;
  updated_at_ms: number;
}

export interface WorkerHealthSummary {
  service_name: string;
  online: boolean;
  last_heartbeat_ms: number | null;
  age_sec: number | null;
  details: Record<string, unknown>;
}

export interface RingAccountSummary {
  ring_account_id: string;
  linking_mode: string;
  auth_status: string;
  token_version: number;
  expires_at_ms: number;
  last_refresh_at_ms: number;
  last_error: string | null;
}

export interface VisionJobItem {
  job_id: string;
  camera_id: string;
  job_type: string;
  status: string;
  attempts: number;
  locked_by: string | null;
  last_error: string | null;
  created_at_ms: number;
  completed_at_ms: number | null;
  duration_ms: number | null;
}

export interface WebhookDedupeItem {
  request_id: string;
  provider: string;
  event_type: string;
  camera_id: string | null;
  received_at_ms: number;
}

export interface TelemetryStreamItem {
  event_id: string;
  camera_id: string;
  room_name: string;
  event_type: string;
  camera_state: string;
  down_tier: string;
  timestamp_ms: number;
}

export interface AnalyzedMediaChunkItem {
  chunk_id: string;
  camera_id: string;
  job_id: string | null;
  external_chunk_key: string;
  source_kind: string;
  status: "PENDING" | "ANALYZING" | "ANALYZED" | "NO_MEDIA" | "FAILED" | string;
  chunk_started_at_ms: number | null;
  chunk_ended_at_ms: number | null;
  frames_analyzed: number;
  frames_with_person: number;
  persons_detected_max: number;
  avg_inference_ms: number;
  final_camera_state: string;
  incident_triggered: boolean;
  detection_summary: string;
  events: string[];
  error_message: string | null;
  created_at_ms: number;
  analyzed_at_ms: number | null;
}

export interface HomeLiveIngestionView {
  home_id: string;
  display_name: string;
  last_webhook_received_ms: number | null;
  ring_accounts: RingAccountSummary[];
  worker_health: {
    vision: WorkerHealthSummary;
    backend: WorkerHealthSummary;
  };
  queue_counts: {
    PENDING: number;
    PROCESSING: number;
    DONE: number;
    FAILED: number;
    [key: string]: number;
  };
  analyzed_chunk_counts?: {
    ANALYZED: number;
    ANALYZING: number;
    NO_MEDIA: number;
    FAILED: number;
    [key: string]: number;
  };
  recent_analyzed_chunks?: AnalyzedMediaChunkItem[];
  recent_jobs: VisionJobItem[];
  recent_webhooks: WebhookDedupeItem[];
  live_frames: LiveCameraFrame[];
  recent_telemetry: TelemetryStreamItem[];
}

export interface ContactItem {
  contact_id: string;
  display_name: string;
  phone_e164: string | null;
  priority_order: number;
  channels: string[];
  enabled: boolean;
}

export interface CaregiverScheduleItem {
  schedule_id: string;
  label: string;
  days_of_week: number[];
  start_local_hhmm: string;
  end_local_hhmm: string;
  late_grace_minutes: number;
  min_duration_minutes: number;
  enabled: boolean;
}

export interface HomeTokenItem {
  token_id: string;
  token_prefix: string;
  role: string;
  label: string;
  expires_at_ms: number | null;
  revoked_at_ms: number | null;
  last_used_at_ms: number | null;
  created_at_ms: number;
}

export type ConsentType =
  | "resident_monitoring"
  | "caregiver_notice"
  | "privacy_policy"
  | "terms_of_service";

export interface ConsentRecordSummary {
  consent_id: string;
  consent_type: ConsentType | string;
  policy_version: string;
  accepted_by: string;
  accepted_at_ms: number;
  revoked_at_ms: number | null;
  notes: string | null;
}

export function getApiBaseUrl(): string {
  if (typeof window !== "undefined") {
    return "/api/backend";
  }
  return (process.env.NEXT_PUBLIC_API_BASE_URL?.trim() || "http://localhost:8080").replace(
    /\/+$/,
    ""
  );
}

function authHeaders(accessToken: string): HeadersInit {
  return {
    Authorization: `Bearer ${accessToken}`,
    "Content-Type": "application/json",
  };
}

async function parseError(res: Response, fallback: string): Promise<string> {
  try {
    const data = (await res.json()) as { detail?: string };
    if (data && typeof data.detail === "string") {
      return data.detail;
    }
  } catch {
    // ignore JSON parse failure
  }
  return `${fallback} (HTTP ${res.status})`;
}

/** Validate Passkey / Admin Key and auto-discover accessible homes. */
export async function fetchAuthSession(accessToken: string): Promise<AuthSessionResponse> {
  const res = await fetch(`${getApiBaseUrl()}/v1/auth/session`, {
    headers: authHeaders(accessToken),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(
      res.status === 401
        ? "Invalid or expired Passkey / Access Token."
        : await parseError(res, "Unable to verify session")
    );
  }
  return (await res.json()) as AuthSessionResponse;
}

export async function createHome(
  payload: { display_name: string; timezone: string; home_id?: string },
  accessToken: string
): Promise<{ home_id: string; display_name: string; timezone: string }> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes`, {
    method: "POST",
    headers: authHeaders(accessToken),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to create home"));
  }
  return (await res.json()) as { home_id: string; display_name: string; timezone: string };
}

export async function updateHomeSettings(
  homeId: string,
  payload: { display_name: string; timezone: string },
  accessToken: string
): Promise<{ home_id: string; display_name: string; timezone: string }> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}`, {
    method: "PUT",
    headers: authHeaders(accessToken),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to update home settings"));
  }
  return (await res.json()) as { home_id: string; display_name: string; timezone: string };
}

/** Read-only GET fetch (never mutates state; safe against SMS link previews). */
export async function fetchIncidentByToken(token: string): Promise<IncidentAckView> {
  const res = await fetch(`${getApiBaseUrl()}/ack/${encodeURIComponent(token)}`, {
    method: "GET",
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(
      res.status === 401
        ? "This alert link has expired or is invalid."
        : await parseError(res, "Unable to load incident")
    );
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
    throw new Error(await parseError(res, "Unable to submit acknowledgment"));
  }
  return (await res.json()) as AckSubmitResponse;
}

export async function fetchHomeCameras(
  homeId: string,
  accessToken: string
): Promise<CameraSummary[]> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/cameras`, {
    headers: authHeaders(accessToken),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load cameras"));
  }
  const data = (await res.json()) as { cameras: CameraSummary[] };
  return data.cameras;
}

export async function saveCameraZones(
  homeId: string,
  cameraId: string,
  zones: ZonePolygon[],
  accessToken: string
): Promise<{ zone_count: number }> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/cameras/${encodeURIComponent(cameraId)}/zones`,
    {
      method: "PUT",
      headers: authHeaders(accessToken),
      body: JSON.stringify({ zones }),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to save zones"));
  }
  return (await res.json()) as { zone_count: number };
}

export async function setHomeAwayOverride(
  homeId: string,
  untilMs: number | null,
  accessToken: string
): Promise<HomeStateSummary> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/away`, {
    method: "POST",
    headers: authHeaders(accessToken),
    body: JSON.stringify({ until_ms: untilMs }),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to update Away mode"));
  }
  return (await res.json()) as HomeStateSummary;
}

export async function fetchHomeDashboard(
  homeId: string,
  accessToken: string
): Promise<{
  state: HomeStateSummary;
  cameras: CameraSummary[];
  visits: CaregiverVisitSummary[];
  alerts: ActivityAlertSummary[];
  incidents: IncidentListItem[];
  digests: DailyDigestSummary[];
  entitlement: HomeEntitlementSummary;
  costTelemetry: HomeCostTelemetry;
  ingestion: HomeLiveIngestionView;
}> {
  const h = authHeaders(accessToken);
  const enc = encodeURIComponent(homeId);
  const [stRes, camRes, visRes, alRes, incRes, digRes, entRes, costRes, ingRes] =
    await Promise.all([
      fetch(`${getApiBaseUrl()}/v1/homes/${enc}/state`, { headers: h, cache: "no-store" }),
      fetch(`${getApiBaseUrl()}/v1/homes/${enc}/cameras`, { headers: h, cache: "no-store" }),
      fetch(`${getApiBaseUrl()}/v1/homes/${enc}/visits`, { headers: h, cache: "no-store" }),
      fetch(`${getApiBaseUrl()}/v1/homes/${enc}/alerts`, { headers: h, cache: "no-store" }),
      fetch(`${getApiBaseUrl()}/v1/homes/${enc}/incidents`, { headers: h, cache: "no-store" }),
      fetch(`${getApiBaseUrl()}/v1/homes/${enc}/digests`, { headers: h, cache: "no-store" }),
      fetch(`${getApiBaseUrl()}/v1/homes/${enc}/entitlement`, { headers: h, cache: "no-store" }),
      fetch(`${getApiBaseUrl()}/v1/homes/${enc}/cost-telemetry`, { headers: h, cache: "no-store" }),
      fetch(`${getApiBaseUrl()}/v1/homes/${enc}/ingestion`, { headers: h, cache: "no-store" }),
    ]);

  const firstFailed = [stRes, camRes, visRes, alRes, incRes, digRes, entRes, costRes, ingRes].find(
    (r) => !r.ok
  );
  if (firstFailed) {
    throw new Error(await parseError(firstFailed, "Unable to load home dashboard"));
  }

  const state = (await stRes.json()) as HomeStateSummary;
  const camerasJson = (await camRes.json()) as { cameras: CameraSummary[] };
  const visitsJson = (await visRes.json()) as { visits: CaregiverVisitSummary[] };
  const alertsJson = (await alRes.json()) as { alerts: ActivityAlertSummary[] };
  const incidentsJson = (await incRes.json()) as { incidents: IncidentListItem[] };
  const digestsJson = (await digRes.json()) as { digests: DailyDigestSummary[] };
  const entitlement = (await entRes.json()) as HomeEntitlementSummary;
  const costTelemetry = (await costRes.json()) as HomeCostTelemetry;
  const ingestion = (await ingRes.json()) as HomeLiveIngestionView;

  return {
    state,
    cameras: camerasJson.cameras,
    visits: visitsJson.visits,
    alerts: alertsJson.alerts,
    incidents: incidentsJson.incidents,
    digests: digestsJson.digests,
    entitlement,
    costTelemetry,
    ingestion,
  };
}

export async function fetchHomeLiveIngestion(
  homeId: string,
  accessToken: string
): Promise<HomeLiveIngestionView> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/ingestion`, {
    headers: authHeaders(accessToken),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to load live ingestion state"));
  }
  return (await res.json()) as HomeLiveIngestionView;
}

export async function probeHomeCameraNow(
  homeId: string,
  cameraId: string,
  accessToken: string
): Promise<{
  job_id: string;
  status: string;
  last_error: string | null;
  camera_id: string;
  has_live_frame: boolean;
  live_frame: LiveCameraFrame | null;
}> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/cameras/${encodeURIComponent(cameraId)}/probe`,
    {
      method: "POST",
      headers: authHeaders(accessToken),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Camera snapshot probe failed"));
  }
  return (await res.json()) as {
    job_id: string;
    status: string;
    last_error: string | null;
    camera_id: string;
    has_live_frame: boolean;
    live_frame: LiveCameraFrame | null;
  };
}

export async function runHomeSimulation(
  homeId: string,
  payload: { scenario: "walk_through" | "fall_drill"; camera_id?: string },
  accessToken: string
): Promise<{ job_id: string; status: string; camera_id: string; scenario: string }> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/simulate`, {
    method: "POST",
    headers: authHeaders(accessToken),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Pipeline simulation failed"));
  }
  return (await res.json()) as {
    job_id: string;
    status: string;
    camera_id: string;
    scenario: string;
  };
}

export async function startHomeRingOAuth(
  homeId: string,
  accessToken: string
): Promise<{ authorize_url: string; state: string }> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/ring/oauth-start`,
    {
      method: "POST",
      headers: authHeaders(accessToken),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to start Ring OAuth flow"));
  }
  return (await res.json()) as { authorize_url: string; state: string };
}

export async function syncHomeRingDevices(
  homeId: string,
  accessToken: string
): Promise<{ accounts_synced: number; camera_count: number }> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/ring/sync`, {
    method: "POST",
    headers: authHeaders(accessToken),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Ring camera sync failed"));
  }
  return (await res.json()) as { accounts_synced: number; camera_count: number };
}

export async function fetchHomeDigests(
  homeId: string,
  accessToken: string
): Promise<DailyDigestSummary[]> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/digests`, {
    headers: authHeaders(accessToken),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load daily summaries"));
  }
  const data = (await res.json()) as { digests: DailyDigestSummary[] };
  return data.digests;
}

export async function generateHomeDigestNow(
  homeId: string,
  accessToken: string
): Promise<DailyDigestSummary> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/digests/generate`,
    {
      method: "POST",
      headers: authHeaders(accessToken),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to generate daily digest"));
  }
  return (await res.json()) as DailyDigestSummary;
}

export async function fetchHomeIncidents(
  homeId: string,
  accessToken: string
): Promise<IncidentListItem[]> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/incidents`, {
    headers: authHeaders(accessToken),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load incidents"));
  }
  const data = (await res.json()) as { incidents: IncidentListItem[] };
  return data.incidents;
}

export async function fetchHomeIncidentDetail(
  homeId: string,
  incidentId: string,
  accessToken: string
): Promise<IncidentAckView> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/incidents/${encodeURIComponent(incidentId)}`,
    {
      headers: authHeaders(accessToken),
      cache: "no-store",
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load incident detail"));
  }
  return (await res.json()) as IncidentAckView;
}

export async function fetchIncidentAuditLog(
  homeId: string,
  incidentId: string,
  accessToken: string
): Promise<MediaAuditEntry[]> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/incidents/${encodeURIComponent(incidentId)}/audit-log`,
    {
      headers: authHeaders(accessToken),
      cache: "no-store",
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load media audit log"));
  }
  const data = (await res.json()) as { entries: MediaAuditEntry[] };
  return data.entries;
}

export async function ackHomeIncident(
  homeId: string,
  incidentId: string,
  action: AckAction,
  accessToken: string
): Promise<AckSubmitResponse> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/incidents/${encodeURIComponent(incidentId)}/ack`,
    {
      method: "POST",
      headers: authHeaders(accessToken),
      body: JSON.stringify({ action }),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to acknowledge incident"));
  }
  return (await res.json()) as AckSubmitResponse;
}

export async function fetchHomeContacts(
  homeId: string,
  accessToken: string
): Promise<ContactItem[]> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/contacts`, {
    headers: authHeaders(accessToken),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load contacts"));
  }
  const data = (await res.json()) as { contacts: ContactItem[] };
  return data.contacts;
}

export async function upsertHomeContact(
  homeId: string,
  payload: {
    contact_id?: string;
    display_name: string;
    phone_e164?: string | null;
    priority_order: number;
    channels: string[];
    quiet_hours_start_local?: string | null;
    quiet_hours_end_local?: string | null;
    enabled?: boolean;
  },
  accessToken: string
): Promise<{ contact_id: string }> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/contacts`, {
    method: "POST",
    headers: authHeaders(accessToken),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to save contact"));
  }
  return (await res.json()) as { contact_id: string };
}

export async function deleteHomeContact(
  homeId: string,
  contactId: string,
  accessToken: string
): Promise<void> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/contacts/${encodeURIComponent(contactId)}`,
    {
      method: "DELETE",
      headers: authHeaders(accessToken),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to delete contact"));
  }
}

export async function fetchHomeSchedules(
  homeId: string,
  accessToken: string
): Promise<CaregiverScheduleItem[]> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/schedules`, {
    headers: authHeaders(accessToken),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load caregiver schedules"));
  }
  const data = (await res.json()) as { schedules: CaregiverScheduleItem[] };
  return data.schedules;
}

export async function upsertCaregiverSchedule(
  homeId: string,
  payload: {
    schedule_id?: string;
    label: string;
    days_of_week: number[];
    start_local_hhmm: string;
    end_local_hhmm: string;
    late_grace_minutes: number;
    min_duration_minutes: number;
    enabled?: boolean;
  },
  accessToken: string
): Promise<{ schedule_id: string }> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/schedules`, {
    method: "POST",
    headers: authHeaders(accessToken),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to save caregiver schedule"));
  }
  return (await res.json()) as { schedule_id: string };
}

export async function deleteCaregiverSchedule(
  homeId: string,
  scheduleId: string,
  accessToken: string
): Promise<void> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/schedules/${encodeURIComponent(scheduleId)}`,
    {
      method: "DELETE",
      headers: authHeaders(accessToken),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to delete schedule"));
  }
}

export async function fetchHomeTokens(
  homeId: string,
  accessToken: string
): Promise<HomeTokenItem[]> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/tokens`, {
    headers: authHeaders(accessToken),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load access passkeys"));
  }
  const data = (await res.json()) as { tokens: HomeTokenItem[] };
  return data.tokens;
}

export async function createHomeToken(
  homeId: string,
  payload: { role: "family_admin" | "family_viewer"; label: string; ttl_days: number },
  accessToken: string
): Promise<{ token_id: string; token: string; role: string; label: string }> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/tokens`, {
    method: "POST",
    headers: authHeaders(accessToken),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to create passkey"));
  }
  return (await res.json()) as { token_id: string; token: string; role: string; label: string };
}

export async function revokeHomeToken(
  homeId: string,
  tokenId: string,
  accessToken: string
): Promise<void> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/tokens/${encodeURIComponent(tokenId)}`,
    {
      method: "DELETE",
      headers: authHeaders(accessToken),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to revoke passkey"));
  }
}

export async function fetchHomeConsents(
  homeId: string,
  accessToken: string
): Promise<ConsentRecordSummary[]> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/consents`, {
    headers: authHeaders(accessToken),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load consent records"));
  }
  const json = (await res.json()) as { consents: ConsentRecordSummary[] };
  return json.consents;
}

export async function recordHomeConsent(
  homeId: string,
  payload: {
    consent_type: ConsentType;
    policy_version: string;
    accepted_by: string;
    notes?: string;
  },
  accessToken: string
): Promise<{ consent_id: string }> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/consent`, {
    method: "POST",
    headers: authHeaders(accessToken),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to record consent"));
  }
  return (await res.json()) as { consent_id: string };
}

export async function startCameraWhepStream(
  homeId: string,
  cameraId: string,
  offerSdp: string,
  accessToken: string
): Promise<{ camera_id: string; answer_sdp: string; session_url: string }> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/cameras/${encodeURIComponent(cameraId)}/whep`,
    {
      method: "POST",
      headers: authHeaders(accessToken),
      body: JSON.stringify({ offer_sdp: offerSdp }),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to open Ring WebRTC live stream"));
  }
  return (await res.json()) as { camera_id: string; answer_sdp: string; session_url: string };
}

export async function closeCameraWhepStream(
  homeId: string,
  cameraId: string,
  sessionUrl: string,
  accessToken: string
): Promise<void> {
  await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/cameras/${encodeURIComponent(cameraId)}/whep`,
    {
      method: "DELETE",
      headers: authHeaders(accessToken),
      body: JSON.stringify({ session_url: sessionUrl }),
    }
  ).catch(() => {});
}

export async function ingestLiveCameraFrame(
  homeId: string,
  cameraId: string,
  frameJpegB64: string,
  accessToken: string
): Promise<LiveCameraFrame> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/cameras/${encodeURIComponent(cameraId)}/ingest-frame`,
    {
      method: "POST",
      headers: authHeaders(accessToken),
      body: JSON.stringify({ frame_jpeg_b64: frameJpegB64 }),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to run pose detection on live frame"));
  }
  const data = (await res.json()) as { status: string; live_frame: LiveCameraFrame };
  return data.live_frame;
}

/* ==========================================================================
   Phase 5: Alert Preferences, Today & Night Timeline, Ask HearthGuard & Trends
   ========================================================================== */

export interface HomePreferences {
  home_id: string;
  display_name: string;
  timezone: string;
  incident_retention_days: number;
  morning_deadline_local: string;
  max_quiet_hours: number;
  bathroom_max_minutes: number;
  night_window_start_local: string;
  night_window_end_local: string;
  night_out_of_bed_max_minutes: number;
  night_restlessness_threshold: number;
  daily_digest_local: string;
  morning_deadline_enabled: boolean;
  max_quiet_hours_enabled: boolean;
  bathroom_dwell_enabled: boolean;
  night_out_of_bed_enabled: boolean;
  night_door_alert_enabled: boolean;
  night_restlessness_enabled: boolean;
  caregiver_schedule_alerts_enabled: boolean;
  daily_digest_enabled: boolean;
  mobility_tracking_enabled: boolean;
  scene_hazards_enabled: boolean;
  vlm_ask_enabled: boolean;
}

export interface OvernightTripItem {
  start_ms: number;
  end_ms: number;
  time_label: string;
  duration_minutes: number;
  rooms: string[];
  door_opened: boolean;
}

export interface OvernightStory {
  status: "quiet" | "unusual" | string;
  window_label: string;
  trip_count: number;
  threshold: number;
  alerts_fired: number;
  headline: string;
  summary: string;
  trips: OvernightTripItem[];
}

export interface TimelineMomentItem {
  id: string;
  timestamp_ms: number;
  time_label: string;
  category: "routine" | "activity" | "caregiver" | "safety" | "alert" | "incident" | "doorway" | "night" | string;
  severity: "ok" | "info" | "warning" | "danger" | string;
  room_name: string;
  title: string;
  detail: string;
  incident_id?: string;
}

export interface HomeTimelineView {
  home_id: string;
  display_name: string;
  local_date: string;
  timezone: string;
  overnight: OvernightStory;
  moments: TimelineMomentItem[];
}

export interface AskHearthGuardResponse {
  question: string;
  answer: string;
  grounding: "structured_telemetry" | "face_blurred_vlm" | string;
  confidence: "high" | "medium" | "limited" | string;
  cited_moments: TimelineMomentItem[];
  attached_frame_b64: string | null;
  coverage_note: string;
  suggested_followups: string[];
  disclaimer: string;
}

export interface TrendDailyPoint {
  local_date: string;
  label: string;
  first_activity_min: number | null;
  last_activity_min: number | null;
  overnight_trips: number;
  activity_events: number;
  active_rooms: number;
  near_misses: number;
  incidents: number;
  visits: number;
  avg_gait_speed_m_s: number | null;
  cadence_spm: number | null;
  sit_to_stand_count: number;
  sit_to_stand_avg_sec: number | null;
  support_leaning_count: number;
  active_minutes: number;
}

export interface MobilitySummaryView {
  avg_gait_speed_m_s: number | null;
  recent_gait_speed_m_s: number | null;
  baseline_gait_speed_m_s: number | null;
  gait_change_pct: number;
  avg_cadence_spm: number | null;
  total_sit_to_stand: number;
  avg_sit_to_stand_sec: number | null;
  total_support_leaning: number;
  avg_active_minutes_per_day: number;
}

export interface TrendObservationItem {
  id: string;
  category: string;
  severity: "steady" | "noteworthy" | "attention" | string;
  title: string;
  summary: string;
}

export interface DoctorSummaryView {
  home_display_name: string;
  period_days: number;
  period_label: string;
  generated_at_ms: number;
  headline: string;
  highlights: string[];
  metrics: {
    days_observed: number;
    avg_morning_start_label: string;
    morning_drift_minutes: number;
    avg_overnight_trips: number;
    restless_nights_count: number;
    incident_count: number;
    near_miss_count: number;
    caregiver_visit_count: number;
    avg_gait_speed_m_s?: number | null;
    total_sit_to_stand?: number;
    avg_sit_to_stand_sec?: number | null;
    total_support_leaning?: number;
  };
  recent_notable_events: { date: string; kind: string; summary: string }[];
  disclaimer: string;
}

export interface HomeTrendsView {
  home_id: string;
  display_name: string;
  days: number;
  daily_points: TrendDailyPoint[];
  mobility_summary?: MobilitySummaryView;
  observations: TrendObservationItem[];
  doctor_summary: DoctorSummaryView;
}

export async function fetchHomePreferences(
  homeId: string,
  accessToken: string
): Promise<HomePreferences> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/preferences`, {
    headers: authHeaders(accessToken),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load alert preferences"));
  }
  return (await res.json()) as HomePreferences;
}

export async function updateHomePreferences(
  homeId: string,
  payload: Partial<Omit<HomePreferences, "home_id" | "display_name" | "timezone">>,
  accessToken: string
): Promise<HomePreferences> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/preferences`, {
    method: "PUT",
    headers: authHeaders(accessToken),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Failed to save alert preferences"));
  }
  return (await res.json()) as HomePreferences;
}

export async function fetchHomeTimeline(
  homeId: string,
  accessToken: string,
  localDate?: string
): Promise<HomeTimelineView> {
  const query = localDate ? `?date=${encodeURIComponent(localDate)}` : "";
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/timeline${query}`,
    {
      headers: authHeaders(accessToken),
      cache: "no-store",
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load daily timeline"));
  }
  return (await res.json()) as HomeTimelineView;
}

export async function askHearthGuard(
  homeId: string,
  question: string,
  accessToken: string
): Promise<AskHearthGuardResponse> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/ask`, {
    method: "POST",
    headers: authHeaders(accessToken),
    body: JSON.stringify({ question }),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to answer question right now"));
  }
  return (await res.json()) as AskHearthGuardResponse;
}

export async function fetchHomeTrends(
  homeId: string,
  accessToken: string,
  days = 56
): Promise<HomeTrendsView> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/trends?days=${days}`,
    {
      headers: authHeaders(accessToken),
      cache: "no-store",
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load routine trends"));
  }
  return (await res.json()) as HomeTrendsView;
}

export async function fetchHomeAnalyzedChunks(
  homeId: string,
  accessToken: string,
  limit = 40
): Promise<AnalyzedMediaChunkItem[]> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/analyzed-chunks?limit=${limit}`,
    {
      headers: authHeaders(accessToken),
      cache: "no-store",
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load analyzed video chunks"));
  }
  const data = (await res.json()) as { chunks: AnalyzedMediaChunkItem[] };
  return data.chunks;
}

export async function scanHomeRingClips(
  homeId: string,
  accessToken: string
): Promise<{
  home_id: string;
  new_clips_found: number;
  processed_jobs: Array<{ job_id: string; status: string; last_error: string | null }>;
}> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/cameras/scan-clips`,
    {
      method: "POST",
      headers: authHeaders(accessToken),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to scan Ring clips"));
  }
  return (await res.json()) as {
    home_id: string;
    new_clips_found: number;
    processed_jobs: Array<{ job_id: string; status: string; last_error: string | null }>;
  };
}

export async function registerHomeCamera(
  homeId: string,
  payload: {
    room_name: string;
    provider: "lan_rtsp" | "edge_device" | "replay_file";
    power_source: "wired" | "battery" | "unknown";
    camera_id?: string;
  },
  accessToken: string
): Promise<{
  camera_id: string;
  home_id: string;
  room_name: string;
  provider: string;
  power_source: string;
  online_status: string;
  video_only_enforced: boolean;
}> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/cameras/register`,
    {
      method: "POST",
      headers: authHeaders(accessToken),
      body: JSON.stringify(payload),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to register camera"));
  }
  return (await res.json()) as {
    camera_id: string;
    home_id: string;
    room_name: string;
    provider: string;
    power_source: string;
    online_status: string;
    video_only_enforced: boolean;
  };
}

export interface RpmMobilityReport {
  schema_version: string;
  home_id: string;
  display_name: string;
  window_days: number;
  disclaimer: string;
  privacy_mode: string;
  summary: {
    avg_walking_speed_mps: number | null;
    avg_cadence_spm: number | null;
    total_sit_to_stand: number;
    avg_sit_to_stand_sec: number | null;
    total_support_leaning_events: number;
    total_active_minutes: number;
    total_near_misses: number;
    total_hazards: number;
    days_with_mobility_data: number;
  };
}

export async function fetchRpmHomeMobility(
  homeId: string,
  accessToken: string,
  days = 28
): Promise<RpmMobilityReport> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/rpm/homes/${encodeURIComponent(homeId)}/mobility?days=${days}`,
    {
      headers: authHeaders(accessToken),
      cache: "no-store",
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load RPM mobility report"));
  }
  return (await res.json()) as RpmMobilityReport;
}

export interface OAuthProvidersStatus {
  google: { enabled: boolean; label: string };
  apple: { enabled: boolean; label: string };
  signup_enabled: boolean;
}

export interface AuthorizedUserItem {
  user_id: string;
  email: string;
  display_name: string;
  role: "super_admin" | "org_admin" | "family_admin" | "family_viewer" | string;
  org_id: string;
  home_id: string | null;
  google_linked: boolean;
  apple_linked: boolean;
  enabled: boolean;
  last_login_at_ms: number | null;
  last_login_provider: string | null;
  created_at_ms: number;
  updated_at_ms: number;
}

export async function fetchOAuthProviders(): Promise<OAuthProvidersStatus> {
  const res = await fetch(`${getApiBaseUrl()}/v1/auth/oauth/providers`, {
    headers: { Accept: "application/json" },
    cache: "no-store",
  });
  if (!res.ok) {
    return {
      google: { enabled: false, label: "Google" },
      apple: { enabled: false, label: "Apple" },
      signup_enabled: false,
    };
  }
  return (await res.json()) as OAuthProvidersStatus;
}

export async function completeOAuthHandoff(code: string): Promise<{
  access_token: string;
  provider: "google" | "apple" | string;
  user: AuthorizedUserItem;
  expires_at_ms: number;
}> {
  const res = await fetch(`${getApiBaseUrl()}/v1/auth/oauth/complete`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ code }),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to complete sign-in"));
  }
  return (await res.json()) as {
    access_token: string;
    provider: "google" | "apple" | string;
    user: AuthorizedUserItem;
    expires_at_ms: number;
  };
}

export async function fetchHomeUsers(
  homeId: string,
  accessToken: string
): Promise<AuthorizedUserItem[]> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/users`, {
    headers: authHeaders(accessToken),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load authorized family emails"));
  }
  const data = (await res.json()) as { users: AuthorizedUserItem[] };
  return data.users;
}

export async function upsertHomeUser(
  homeId: string,
  payload: {
    email: string;
    display_name: string;
    role: "family_admin" | "family_viewer";
    enabled?: boolean;
  },
  accessToken: string
): Promise<AuthorizedUserItem> {
  const res = await fetch(`${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/users`, {
    method: "POST",
    headers: authHeaders(accessToken),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to authorize family email"));
  }
  const data = (await res.json()) as { user: AuthorizedUserItem };
  return data.user;
}

export async function deleteHomeUser(
  homeId: string,
  userId: string,
  accessToken: string
): Promise<void> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/homes/${encodeURIComponent(homeId)}/users/${encodeURIComponent(userId)}`,
    {
      method: "DELETE",
      headers: authHeaders(accessToken),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to remove family sign-in email"));
  }
}

// --- Platform Owner System-Wide Video Reprocessing & Re-Summarization ---

export type ReprocessMode = "full_vision" | "resummarize_only";
export type ReprocessApplyMode = "dry_run" | "commit";

export interface AdminReprocessHomeInfo {
  home_id: string;
  display_name: string;
  org_id: string;
  timezone: string;
  camera_count: number;
  recording_camera_count: number;
  ring_linked: boolean;
  vlm_enabled: boolean;
  scene_hazards_enabled: boolean;
  chunks_last_2d: number;
  stale_chunks_last_2d: number;
}

export interface AdminReprocessOverview {
  vision_pipeline_version: string;
  summary_pipeline_version: string;
  default_date_start: string;
  default_date_end: string;
  worker_health: {
    service_name: string;
    online: boolean;
    age_sec: number | null;
    model_name?: string | null;
    details: Record<string, unknown>;
  };
  queue_depth: {
    live_pending: number;
    backfill_pending: number;
    processing: number;
  };
  version_breakdown: {
    chunks_last_2d_total: number;
    chunks_stale_count: number;
    chunks_by_version: Record<string, number>;
    digests_last_2d_total: number;
    digests_stale_count: number;
    digests_by_version: Record<string, number>;
  };
  homes: AdminReprocessHomeInfo[];
}

export interface ReprocessMetricsSnapshot {
  telemetry_event_count: number;
  activity_event_count: number;
  overnight_trips: number;
  night_bed_exits: number;
  visit_count: number;
  near_miss_count: number;
  existing_incident_count: number;
  false_alarm_count: number;
  candidate_incident_count: number;
  avg_gait_speed_m_s: number | null;
  sit_to_stand_count: number;
  support_leaning_count: number;
  room_activity_counts: Record<string, number>;
  digest_narrative: string;
  digest_summary_text: string;
  pipeline_versions_present: string[];
}

export interface ReprocessItemDiff {
  telemetry_event_delta?: number;
  activity_event_delta?: number;
  overnight_trips_delta?: number;
  visit_delta?: number;
  near_miss_delta?: number;
  sit_to_stand_delta?: number;
  support_leaning_delta?: number;
  gait_speed_delta_m_s?: number | null;
  digest_changed?: boolean;
  narrative_changed?: boolean;
  prior_false_alarms?: number;
  still_triggered_false_alarms?: number;
  suppressed_false_alarms?: number;
  candidate_incident_triggers?: number;
  new_unmatched_candidate_incidents?: number;
}

export interface ReprocessRunItem {
  item_id: string;
  home_id: string;
  home_display_name: string;
  local_date: string;
  window_start_ms: number;
  window_end_ms: number;
  status: string;
  clips_found: number;
  clips_processed: number;
  clips_skipped_no_media: number;
  frames_analyzed: number;
  inference_cpu_ms: number;
  egress_mb: number;
  vlm_calls: number;
  vlm_opted_in: boolean;
  before_metrics: ReprocessMetricsSnapshot;
  after_metrics: ReprocessMetricsSnapshot;
  diff: ReprocessItemDiff;
  can_promote: boolean;
  error_message: string | null;
  created_at_ms: number;
  completed_at_ms: number | null;
  promoted_at_ms: number | null;
}

export interface ReprocessRun {
  run_id: string;
  initiated_by_email: string;
  mode: ReprocessMode;
  apply_mode: ReprocessApplyMode;
  target_scope: "all_homes" | "selected_homes" | string;
  target_home_ids: string[];
  date_start: string;
  date_end: string;
  respect_vlm_opt_in: boolean;
  target_vision_version: string;
  target_summary_version: string;
  status: "QUEUED" | "RUNNING" | "COMPLETED" | "PROMOTED" | "FAILED" | "CANCELLED" | string;
  items_total: number;
  items_done: number;
  items_failed: number;
  clips_found: number;
  clips_processed: number;
  clips_skipped_no_media: number;
  frames_analyzed: number;
  inference_cpu_ms: number;
  egress_mb: number;
  vlm_calls: number;
  summary_diff: Record<string, number>;
  error_message: string | null;
  created_at_ms: number;
  started_at_ms: number | null;
  completed_at_ms: number | null;
  promoted_at_ms: number | null;
  items?: ReprocessRunItem[];
}

export async function fetchAdminReprocessOverview(
  accessToken: string
): Promise<AdminReprocessOverview> {
  const res = await fetch(`${getApiBaseUrl()}/v1/admin/reprocess/overview`, {
    headers: authHeaders(accessToken),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load platform admin overview"));
  }
  return (await res.json()) as AdminReprocessOverview;
}

export async function fetchAdminReprocessRuns(
  accessToken: string,
  limit = 25
): Promise<ReprocessRun[]> {
  const res = await fetch(`${getApiBaseUrl()}/v1/admin/reprocess/runs?limit=${limit}`, {
    headers: authHeaders(accessToken),
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load reprocessing runs"));
  }
  const data = (await res.json()) as { runs: ReprocessRun[] };
  return data.runs;
}

export async function fetchAdminReprocessRunDetail(
  runId: string,
  accessToken: string
): Promise<ReprocessRun> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/admin/reprocess/runs/${encodeURIComponent(runId)}`,
    {
      headers: authHeaders(accessToken),
      cache: "no-store",
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to load reprocessing run details"));
  }
  const data = (await res.json()) as { run: ReprocessRun };
  return data.run;
}

export async function createAdminReprocessRun(
  payload: {
    mode: ReprocessMode;
    apply_mode: ReprocessApplyMode;
    date_start: string;
    date_end: string;
    home_ids?: string[] | null;
    respect_vlm_opt_in?: boolean;
  },
  accessToken: string
): Promise<ReprocessRun> {
  const res = await fetch(`${getApiBaseUrl()}/v1/admin/reprocess/runs`, {
    method: "POST",
    headers: authHeaders(accessToken),
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to start reprocessing run"));
  }
  const data = (await res.json()) as { run: ReprocessRun };
  return data.run;
}

export async function promoteAdminReprocessRun(
  runId: string,
  accessToken: string
): Promise<ReprocessRun> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/admin/reprocess/runs/${encodeURIComponent(runId)}/promote`,
    {
      method: "POST",
      headers: authHeaders(accessToken),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to promote dry-run results"));
  }
  const data = (await res.json()) as { run: ReprocessRun };
  return data.run;
}

export async function cancelAdminReprocessRun(
  runId: string,
  accessToken: string
): Promise<ReprocessRun> {
  const res = await fetch(
    `${getApiBaseUrl()}/v1/admin/reprocess/runs/${encodeURIComponent(runId)}/cancel`,
    {
      method: "POST",
      headers: authHeaders(accessToken),
    }
  );
  if (!res.ok) {
    throw new Error(await parseError(res, "Unable to cancel reprocessing run"));
  }
  const data = (await res.json()) as { run: ReprocessRun };
  return data.run;
}
