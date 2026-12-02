/** Human-friendly copy & formatting helpers so families never see raw system enums or jargon. */

export function formatOccupancyLabel(state: string | null | undefined): string {
  switch (state) {
    case "HOME_OCCUPIED":
      return "At home";
    case "AWAY":
      return "Away / With Me";
    case "VISIT_ACTIVE":
      return "Caregiver or visitor present";
    default:
      return "Monitoring active";
  }
}

export function formatCameraStateLabel(state: string | null | undefined): string {
  switch (state) {
    case "ACTIVE":
      return "Movement seen";
    case "WATCH":
      return "Checking room";
    case "IDLE":
    case "COOLDOWN":
    case "online":
    case "ONLINE":
      return "Watching quietly";
    case "DOWN_SUSPECTED":
    case "INCIDENT":
      return "Safety alert";
    case "offline":
    case "OFFLINE":
      return "Offline";
    default:
      return state ? state.replace(/_/g, " ").toLowerCase() : "Watching quietly";
  }
}

export function formatDownTierLabel(tier: string | null | undefined): string {
  switch (tier) {
    case "FALL_EVENT":
      return "Sudden fall detected";
    case "TIER1_OPEN_FLOOR":
      return "Person on floor";
    case "TIER2_AMBIGUOUS":
      return "Extended time on floor";
    case "BLIND_SPOT_DISAPPEARANCE":
      return "Left view unexpectedly";
    case "NONE":
      return "Routine check";
    default:
      return "Possible fall";
  }
}

export function formatIncidentStatusLabel(status: string | null | undefined): string {
  switch (status) {
    case "OPEN":
      return "Needs attention";
    case "ACKED":
      return "Handled";
    case "FALSE_ALARM":
      return "Dismissed (false alarm)";
    case "CALLED_911":
      return "911 called by family";
    case "RESOLVED":
      return "Resolved";
    default:
      return status ?? "Recorded";
  }
}

export function formatRuleTypeLabel(ruleType: string): string {
  switch (ruleType) {
    case "morning_deadline":
      return "Morning routine check-in";
    case "max_quiet_hours":
      return "Quiet daytime check-in";
    case "bathroom_dwell":
      return "Extended bathroom time";
    case "night_out_of_bed":
      return "Extended time up at night";
    case "night_entry_door":
      return "Nighttime front door";
    case "night_restlessness":
      return "Unusual nighttime activity";
    case "away_checkin":
      return "Away status check-in";
    case "device_offline":
      return "Camera offline";
    case "webhook_silence":
      return "Camera connection check";
    case "integration_revoked":
      return "Ring connection paused";
    case "caregiver_late":
      return "Caregiver running late";
    case "caregiver_missed":
      return "Missed caregiver visit";
    case "caregiver_short":
      return "Shorter caregiver visit";
    case "trip_hazard":
      return "Possible trip hazard";
    case "kitchen_safety":
      return "Kitchen safety check";
    default:
      return ruleType.replace(/_/g, " ");
  }
}

export function formatVisitStatusLabel(status: string): string {
  switch (status) {
    case "ACTIVE":
      return "In progress";
    case "COMPLETED":
      return "Completed";
    case "SHORT":
      return "Shorter than scheduled";
    case "LATE":
      return "Arrived late";
    case "MISSED":
      return "Missed visit";
    default:
      return status.replace(/_/g, " ").toLowerCase();
  }
}

export function formatRoleLabel(role: string | null | undefined): string {
  switch (role) {
    case "family_admin":
      return "Family Admin";
    case "family_viewer":
      return "Family Member";
    case "org_admin":
      return "Care Coordinator";
    case "super_admin":
      return "Administrator";
    default:
      return "Family";
  }
}

export function formatClock24To12(hhmm: string): string {
  const [hRaw, mRaw] = hhmm.split(":");
  const h = Number(hRaw);
  const m = Number(mRaw);
  if (Number.isNaN(h) || Number.isNaN(m)) return hhmm;
  const suffix = h < 12 ? "AM" : "PM";
  const h12 = h % 12 === 0 ? 12 : h % 12;
  return `${h12}:${String(m).padStart(2, "0")} ${suffix}`;
}

export function formatRelativeTime(tsMs: number | null | undefined): string {
  if (!tsMs) return "No activity yet";
  const diffSec = Math.max(0, Math.round((Date.now() - tsMs) / 1000));
  if (diffSec < 45) return "Just now";
  if (diffSec < 3600) return `${Math.max(1, Math.round(diffSec / 60))}m ago`;
  if (diffSec < 86_400) {
    const hrs = Math.round(diffSec / 3600);
    return `${hrs}h ago`;
  }
  return new Date(tsMs).toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

export function formatDateLong(localDate: string): string {
  const [year, month, day] = localDate.split("-").map((part) => Number(part));
  if (!year || !month || !day) return localDate;
  return new Intl.DateTimeFormat(undefined, {
    weekday: "long",
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  }).format(new Date(Date.UTC(year, month - 1, day)));
}
