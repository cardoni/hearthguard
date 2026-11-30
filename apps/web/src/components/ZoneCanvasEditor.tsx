"use client";

import { type MouseEvent, useEffect, useRef, useState } from "react";
import { type Point2D, type ZonePolygon, type ZoneType, saveCameraZones } from "@/lib/api";

const ZONE_META: Record<ZoneType, { label: string; color: string; tip: string }> = {
  bed: {
    label: "Bed",
    color: "#38bdf8",
    tip: "Outline the elevated mattress surface so lying in bed is never flagged as a fall.",
  },
  couch_chair: {
    label: "Couch / Chair",
    color: "#a78bfa",
    tip: "Outline couches and recliners where resting horizontally is normal.",
  },
  exit_doorway: {
    label: "Room Exit Doorway",
    color: "#4ade80",
    tip: "Draw on the FLOOR threshold where ankles/feet cross when leaving this room.",
  },
  bathroom_door: {
    label: "Bathroom Doorway",
    color: "#f472b6",
    tip: "Draw on the FLOOR threshold leading into the bathroom to drive solo dwell timers.",
  },
  entry_door: {
    label: "Home Entry Door",
    color: "#fbbf24",
    tip: "Draw on the FLOOR inside the front entry door for Away mode and caregiver visit logs.",
  },
};

export function ZoneCanvasEditor() {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [homeId, setHomeId] = useState("home_demo");
  const [cameraId, setCameraId] = useState("cam_living");
  const [accessToken, setAccessToken] = useState("");
  const [selectedType, setSelectedType] = useState<ZoneType>("bed");
  const [zoneName, setZoneName] = useState("Main Bed");
  const [draftPoints, setDraftPoints] = useState<Point2D[]>([]);
  const [kbdX, setKbdX] = useState("0.25");
  const [kbdY, setKbdY] = useState("0.60");
  const [zones, setZones] = useState<ZonePolygon[]>([]);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);

    ctx.fillStyle = "#0f172a";
    ctx.fillRect(0, 0, w, h);
    ctx.strokeStyle = "#1e293b";
    ctx.lineWidth = 1;
    for (let x = 0; x <= w; x += 40) {
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, h);
      ctx.stroke();
    }
    for (let y = 0; y <= h; y += 40) {
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(w, y);
      ctx.stroke();
    }

    for (const z of zones) {
      const first = z.points[0];
      if (!first) continue;
      const meta = ZONE_META[z.zone_type];
      ctx.beginPath();
      ctx.moveTo(first.x * w, first.y * h);
      for (let i = 1; i < z.points.length; i++) {
        const pt = z.points[i];
        if (pt) ctx.lineTo(pt.x * w, pt.y * h);
      }
      ctx.closePath();
      ctx.fillStyle = `${meta.color}33`;
      ctx.fill();
      ctx.strokeStyle = meta.color;
      ctx.lineWidth = 2.5;
      ctx.stroke();

      ctx.fillStyle = "#f8fafc";
      ctx.font = "bold 13px sans-serif";
      ctx.fillText(`${z.name} (${z.zone_type})`, first.x * w + 6, Math.max(16, first.y * h + 16));
    }

    if (draftPoints.length > 0) {
      const meta = ZONE_META[selectedType];
      const first = draftPoints[0];
      if (first) {
        ctx.beginPath();
        ctx.moveTo(first.x * w, first.y * h);
        for (let i = 1; i < draftPoints.length; i++) {
          const pt = draftPoints[i];
          if (pt) ctx.lineTo(pt.x * w, pt.y * h);
        }
        ctx.strokeStyle = meta.color;
        ctx.lineWidth = 2;
        ctx.stroke();
      }
      for (const pt of draftPoints) {
        ctx.beginPath();
        ctx.arc(pt.x * w, pt.y * h, 5, 0, Math.PI * 2);
        ctx.fillStyle = meta.color;
        ctx.fill();
      }
    }
  }, [zones, draftPoints, selectedType]);

  function handleCanvasClick(event: MouseEvent<HTMLCanvasElement>) {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const x = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
    const y = Math.min(1, Math.max(0, (event.clientY - rect.top) / rect.height));
    setDraftPoints((prev) => [...prev, { x: Number(x.toFixed(4)), y: Number(y.toFixed(4)) }]);
  }

  function addKeyboardPoint() {
    const x = Number.parseFloat(kbdX);
    const y = Number.parseFloat(kbdY);
    if (Number.isNaN(x) || Number.isNaN(y) || x < 0 || x > 1 || y < 0 || y > 1) {
      setStatusMsg("Enter normalized X and Y coordinates between 0.0 and 1.0.");
      return;
    }
    setDraftPoints((prev) => [...prev, { x: Number(x.toFixed(4)), y: Number(y.toFixed(4)) }]);
    setStatusMsg(`Added vertex (${x.toFixed(2)}, ${y.toFixed(2)}) via keyboard.`);
  }

  function insertPresetRectangle() {
    const preset: Point2D[] = [
      { x: 0.25, y: 0.45 },
      { x: 0.75, y: 0.45 },
      { x: 0.75, y: 0.85 },
      { x: 0.25, y: 0.85 },
    ];
    setDraftPoints(preset);
    setStatusMsg("Inserted 4-point center rectangle preset. Select Complete Polygon to add it.");
  }

  function finishPolygon() {
    if (draftPoints.length < 3) {
      setStatusMsg("Add at least 3 corner points via click or keyboard to form a polygon.");
      return;
    }
    const newZone: ZonePolygon = {
      zone_id: `zone_${Date.now()}`,
      name: zoneName.trim() || ZONE_META[selectedType].label,
      zone_type: selectedType,
      points: draftPoints,
    };
    setZones((prev) => [...prev, newZone]);
    setDraftPoints([]);
    setStatusMsg(`Added '${newZone.name}' (${newZone.zone_type}).`);
  }

  async function handleSaveAll() {
    if (!accessToken.trim()) {
      setStatusMsg("Enter your Home Access Token or Admin API Key to save zones.");
      return;
    }
    setSaving(true);
    setStatusMsg(null);
    try {
      const res = await saveCameraZones(homeId.trim(), cameraId.trim(), zones, accessToken.trim());
      setStatusMsg(`Saved ${res.zone_count} zone(s) for ${cameraId}.`);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "Unable to save zones.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-labelledby="zones-heading">
      <div className="card">
        <h1 id="zones-heading" style={{ marginTop: 0 }}>
          Camera Zone Editor (Perspective-Safe Setup)
        </h1>
        <p className="muted">
          Everything outside drawn polygons defaults to <strong>floor</strong>. Doorway zones are
          always tested against the resident&apos;s ankle/ground-contact point — never hips.
        </p>

        <div className="actions-grid two-col">
          <label>
            <span className="muted">Home ID</span>
            <input
              type="text"
              className="field-input"
              value={homeId}
              onChange={(e) => setHomeId(e.target.value)}
            />
          </label>
          <label>
            <span className="muted">Camera ID</span>
            <input
              type="text"
              className="field-input"
              value={cameraId}
              onChange={(e) => setCameraId(e.target.value)}
            />
          </label>
        </div>

        <div className="actions-grid two-col" style={{ marginTop: "0.75rem" }}>
          <label>
            <span className="muted">Zone Type</span>
            <select
              className="field-input"
              value={selectedType}
              onChange={(e) => {
                const next = e.target.value as ZoneType;
                setSelectedType(next);
                setZoneName(ZONE_META[next].label);
              }}
            >
              {(Object.keys(ZONE_META) as ZoneType[]).map((zt) => (
                <option key={zt} value={zt}>
                  {ZONE_META[zt].label} ({zt})
                </option>
              ))}
            </select>
          </label>
          <label>
            <span className="muted">Zone Label</span>
            <input
              type="text"
              className="field-input"
              value={zoneName}
              onChange={(e) => setZoneName(e.target.value)}
            />
          </label>
        </div>

        <p className="muted" style={{ marginTop: "0.75rem" }}>
          <strong>Tip:</strong> {ZONE_META[selectedType].tip}
        </p>

        <canvas
          ref={canvasRef}
          width={640}
          height={360}
          onClick={handleCanvasClick}
          aria-label="Interactive camera zone drawing canvas. Click to place polygon vertices, or use the keyboard coordinate controls below."
          style={{
            width: "100%",
            height: "auto",
            borderRadius: 10,
            border: "2px solid #334155",
            cursor: "crosshair",
            display: "block",
          }}
        />

        <fieldset
          style={{
            border: "1px solid #334155",
            borderRadius: 10,
            padding: "0.75rem",
            marginTop: "0.75rem",
          }}
        >
          <legend className="muted">Keyboard-Accessible Point Controls (WCAG 2.2 AA)</legend>
          <div className="actions-grid two-col" style={{ marginTop: "0.25rem" }}>
            <label>
              <span className="muted">Normalized X (0.0 – 1.0)</span>
              <input
                type="number"
                step="0.05"
                min="0"
                max="1"
                className="field-input"
                value={kbdX}
                onChange={(e) => setKbdX(e.target.value)}
              />
            </label>
            <label>
              <span className="muted">Normalized Y (0.0 – 1.0)</span>
              <input
                type="number"
                step="0.05"
                min="0"
                max="1"
                className="field-input"
                value={kbdY}
                onChange={(e) => setKbdY(e.target.value)}
              />
            </label>
          </div>
          <div className="actions-grid two-col">
            <button type="button" className="btn btn-secondary" onClick={addKeyboardPoint}>
              Add Keyboard Point
            </button>
            <button type="button" className="btn btn-secondary" onClick={insertPresetRectangle}>
              Insert Center Box Preset
            </button>
          </div>
        </fieldset>

        <div className="actions-grid two-col" style={{ marginTop: "0.75rem" }}>
          <button type="button" className="btn btn-primary" onClick={finishPolygon}>
            Complete Polygon ({draftPoints.length} pts)
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => setDraftPoints((prev) => prev.slice(0, -1))}
            disabled={draftPoints.length === 0}
          >
            Undo Last Point
          </button>
        </div>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Configured Zones ({zones.length})</h2>
        {zones.length === 0 ? (
          <p className="muted">No zones added yet. Add 3+ points above to create one.</p>
        ) : (
          <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
            {zones.map((z) => (
              <li
                key={z.zone_id}
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: "0.75rem",
                  padding: "0.5rem 0",
                  borderBottom: "1px solid #334155",
                }}
              >
                <span>
                  <strong>{z.name}</strong> (<code>{z.zone_type}</code>, {z.points.length} pts)
                </span>
                <button
                  type="button"
                  className="btn btn-danger"
                  style={{ minHeight: 44, padding: "0.45rem 0.9rem" }}
                  onClick={() => setZones((prev) => prev.filter((item) => item.zone_id !== z.zone_id))}
                >
                  Remove
                </button>
              </li>
            ))}
          </ul>
        )}

        <label style={{ display: "block", marginTop: "1rem" }}>
          <span className="muted">Home Access Token or Admin Key (kept in memory only)</span>
          <input
            type="password"
            className="field-input"
            value={accessToken}
            onChange={(e) => setAccessToken(e.target.value)}
            placeholder="Bearer hg_home_... or Admin Key"
          />
        </label>

        <div className="actions-grid" style={{ marginTop: "0.75rem" }}>
          <button type="button" className="btn btn-ok" onClick={handleSaveAll} disabled={saving}>
            {saving ? "Saving Zones..." : "Save Zones to Backend"}
          </button>
        </div>

        {statusMsg && (
          <p role="status" aria-live="polite" style={{ marginTop: "0.75rem" }}>
            {statusMsg}
          </p>
        )}
      </div>
    </section>
  );
}
