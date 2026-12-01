import type { ZoneType } from "@/lib/api";

/**
 * Setup presets for the zone editor.
 *
 * Several presets share one stored `zone_type` because that value is the
 * detector behavior, not the family's name for the place. Interior doors and
 * room exits both persist as `exit_doorway`. Dining chairs, office chairs, and
 * wheelchairs persist as `seating`, which does not suppress fall detection.
 */

export interface ZonePreset {
  id: ZonePresetId;
  group: ZonePresetGroupId;
  /** Short name used in the suggested label. */
  label: string;
  optionLabel: string;
  zoneType: ZoneType;
  tip: string;
}

export type ZonePresetId =
  | "bed"
  | "couch"
  | "dining_chair"
  | "office_chair"
  | "wheelchair"
  | "room_exit"
  | "interior_door"
  | "bathroom_door"
  | "entry_door";

export type ZonePresetGroupId = "rest" | "seating" | "threshold";

export const ZONE_PRESETS: readonly ZonePreset[] = [
  {
    id: "bed",
    group: "rest",
    label: "Bed",
    optionLabel: "Bed",
    zoneType: "bed",
    tip: "Outline the elevated mattress surface so lying in bed is never flagged as a fall.",
  },
  {
    id: "couch",
    group: "rest",
    label: "Couch",
    optionLabel: "Couch / recliner",
    zoneType: "couch_chair",
    tip: "Outline couches and recliners where resting horizontally is normal.",
  },
  {
    id: "dining_chair",
    group: "seating",
    label: "Dining Chair",
    optionLabel: "Dining chair",
    zoneType: "seating",
    tip: "Outline the chair. Sitting here is ignored. A person lying across it still alerts as a fall.",
  },
  {
    id: "office_chair",
    group: "seating",
    label: "Office Chair",
    optionLabel: "Office chair",
    zoneType: "seating",
    tip: "Outline the chair. Sitting here is ignored. A person lying across it still alerts as a fall.",
  },
  {
    id: "wheelchair",
    group: "seating",
    label: "Wheelchair",
    optionLabel: "Wheelchair",
    zoneType: "seating",
    tip: "Outline where the wheelchair is parked. This label does not suppress fall detection.",
  },
  {
    id: "room_exit",
    group: "threshold",
    label: "Room Exit",
    optionLabel: "Room exit",
    zoneType: "exit_doorway",
    tip: "Draw on the floor threshold where ankles cross when leaving this room.",
  },
  {
    id: "interior_door",
    group: "threshold",
    label: "Interior Door",
    optionLabel: "Interior door",
    zoneType: "exit_doorway",
    tip: "Draw on the floor threshold of an interior door. Detection matches a room exit.",
  },
  {
    id: "bathroom_door",
    group: "threshold",
    label: "Bathroom Door",
    optionLabel: "Bathroom doorway",
    zoneType: "bathroom_door",
    tip: "Draw on the floor threshold outside the bathroom. This starts the solo dwell timer.",
  },
  {
    id: "entry_door",
    group: "threshold",
    label: "Home Entry",
    optionLabel: "Home entry",
    zoneType: "entry_door",
    tip: "Draw on the floor inside the front door. This drives Away mode and caregiver visit logs.",
  },
];

export const ZONE_PRESET_GROUPS: readonly {
  id: ZonePresetGroupId;
  label: string;
  presets: readonly ZonePreset[];
}[] = [
  {
    id: "rest",
    label: "Resting surfaces (lying down here is normal)",
    presets: ZONE_PRESETS.filter((preset) => preset.group === "rest"),
  },
  {
    id: "seating",
    label: "Seating (a fall here still alerts)",
    presets: ZONE_PRESETS.filter((preset) => preset.group === "seating"),
  },
  {
    id: "threshold",
    label: "Thresholds (track leaving the room or home)",
    presets: ZONE_PRESETS.filter((preset) => preset.group === "threshold"),
  },
];

const ZONE_DRAW_COLOR: Record<ZoneType, string> = {
  bed: "#38bdf8",
  couch_chair: "#2dd4bf",
  seating: "#c084fc",
  exit_doorway: "#4ade80",
  bathroom_door: "#fb923c",
  entry_door: "#fbbf24",
};

export function zonePresetById(id: ZonePresetId): ZonePreset {
  const preset = ZONE_PRESETS.find((item) => item.id === id);
  if (!preset) {
    throw new Error(`Unknown zone preset: ${id}`);
  }
  return preset;
}

export function zoneDrawColor(zoneType: string): string {
  if (zoneType in ZONE_DRAW_COLOR) {
    return ZONE_DRAW_COLOR[zoneType as ZoneType];
  }
  return "#94a3b8";
}

export function behaviorLabel(zoneType: string): string {
  switch (zoneType) {
    case "bed":
      return "Bed";
    case "couch_chair":
      return "Couch / recliner";
    case "seating":
      return "Seating";
    case "exit_doorway":
      return "Room exit";
    case "bathroom_door":
      return "Bathroom doorway";
    case "entry_door":
      return "Home entry";
    case "floor":
      return "Open floor";
    default:
      return zoneType;
  }
}

/**
 * Suggest a family-facing zone name from the camera room and the chosen preset.
 * A second zone with the same suggestion gets a numeric suffix.
 */
export function suggestZoneLabel(
  roomName: string | null | undefined,
  presetLabel: string,
  existingNames: readonly string[],
): string {
  const room = (roomName ?? "").replace(/\s+/g, " ").trim();
  const base = room ? `${room} ${presetLabel}` : presetLabel;
  const taken = new Set(
    existingNames.map((name) => name.trim().toLowerCase()).filter((name) => name.length > 0),
  );
  if (!taken.has(base.toLowerCase())) {
    return base;
  }
  let suffix = 2;
  while (taken.has(`${base} ${suffix}`.toLowerCase())) {
    suffix += 1;
  }
  return `${base} ${suffix}`;
}
