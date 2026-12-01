import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { suggestZoneLabel, zonePresetById } from "./zonePresets.ts";

describe("suggestZoneLabel", () => {
  it("uses the preset name when the camera has no room", () => {
    assert.equal(suggestZoneLabel("", "Bed", []), "Bed");
    assert.equal(suggestZoneLabel(null, "Bed", []), "Bed");
  });

  it("prefixes the camera room name", () => {
    assert.equal(
      suggestZoneLabel("Kitchen/Dining Room", "Bed", []),
      "Kitchen/Dining Room Bed",
    );
  });

  it("disambiguates against names already on the camera", () => {
    assert.equal(
      suggestZoneLabel("Kitchen/Dining Room", "Bed", ["Kitchen/Dining Room Bed"]),
      "Kitchen/Dining Room Bed 2",
    );
    assert.equal(
      suggestZoneLabel("Kitchen/Dining Room", "Bed", [
        "Kitchen/Dining Room Bed",
        "kitchen/dining room bed 2",
      ]),
      "Kitchen/Dining Room Bed 3",
    );
  });

  it("ignores blank existing names", () => {
    assert.equal(suggestZoneLabel("Hall", "Bathroom Door", ["  "]), "Hall Bathroom Door");
  });
});

describe("zone presets", () => {
  it("maps chairs to seating and interior doors to room exits", () => {
    assert.equal(zonePresetById("dining_chair").zoneType, "seating");
    assert.equal(zonePresetById("office_chair").zoneType, "seating");
    assert.equal(zonePresetById("wheelchair").zoneType, "seating");
    assert.equal(zonePresetById("interior_door").zoneType, "exit_doorway");
    assert.equal(zonePresetById("room_exit").zoneType, "exit_doorway");
    assert.equal(zonePresetById("couch").zoneType, "couch_chair");
    assert.equal(zonePresetById("bed").zoneType, "bed");
  });
});
