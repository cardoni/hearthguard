"use client";

import { type MouseEvent, useCallback, useEffect, useRef, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { WhepLiveStreamPanel } from "@/components/WhepLiveStreamPanel";
import { useAuth } from "@/context/AuthContext";
import {
  type CameraSummary,
  type Point2D,
  type ZonePolygon,
  type ZoneType,
  fetchHomeCameras,
  fetchHomeLiveIngestion,
  probeHomeCameraNow,
  saveCameraZones,
} from "@/lib/api";

const ZONE_META: Record<ZoneType, { label: string; color: string; tip: string }> = {
  bed: {
    label: "Bed",
    color: "#38bdf8",
    tip: "Outline the elevated mattress surface so lying in bed is never flagged as a fall.",
  },
  couch_chair: {
    label: "Couch / Chair",
    color: "#2dd4bf",
    tip: "Outline couches and recliners where resting horizontally is normal.",
  },
  exit_doorway: {
    label: "Room Exit Doorway",
    color: "#4ade80",
    tip: "Draw on the FLOOR threshold where ankles/feet cross when leaving this room.",
  },
  bathroom_door: {
    label: "Bathroom Doorway",
    color: "#fb923c",
    tip: "Draw on the FLOOR threshold leading into the bathroom to drive solo dwell timers.",
  },
  entry_door: {
    label: "Home Entry Door",
    color: "#fbbf24",
    tip: "Draw on the FLOOR inside the front entry door for Away mode and caregiver visit logs.",
  },
};

export function ZoneCanvasEditor() {
  const { activeHomeId, activeHome, accessToken, principal, refreshSession } = useAuth();
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const bgImgRef = useRef<HTMLImageElement | null>(null);

  const [cameras, setCameras] = useState<CameraSummary[]>([]);
  const [cameraId, setCameraId] = useState("");
  const [customCamId, setCustomCamId] = useState("");
  const [bgFrameB64, setBgFrameB64] = useState<string | null>(null);
  const [bgTick, setBgTick] = useState(0);

  const [selectedType, setSelectedType] = useState<ZoneType>("bed");
  const [zoneName, setZoneName] = useState("Main Bed");
  const [draftPoints, setDraftPoints] = useState<Point2D[]>([]);
  const [kbdX, setKbdX] = useState("0.25");
  const [kbdY, setKbdY] = useState("0.60");
  const [zones, setZones] = useState<ZonePolygon[]>([]);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [probing, setProbing] = useState(false);
  const [showLiveStream, setShowLiveStream] = useState(false);

  const canWrite = Boolean(principal?.can_write);
  const effectiveCameraId = cameraId === "__custom__" ? customCamId.trim() : cameraId;
  const selectedCamObj = cameras.find((c) => c.camera_id === cameraId);

  const loadCamerasAndFrames = useCallback(async () => {
    if (!activeHomeId || !accessToken) return;
    try {
      const [cams, ing] = await Promise.all([
        fetchHomeCameras(activeHomeId, accessToken),
        fetchHomeLiveIngestion(activeHomeId, accessToken),
      ]);
      setCameras(cams);
      let queryCam: string | null = null;
      if (typeof window !== "undefined") {
        queryCam = new URLSearchParams(window.location.search).get("camera");
      }
      setCameraId((prev) => {
        if (prev && (prev === "__custom__" || cams.some((c) => c.camera_id === prev))) {
          return prev;
        }
        if (queryCam && cams.some((c) => c.camera_id === queryCam)) {
          return queryCam;
        }
        return cams[0]?.camera_id ?? "__custom__";
      });

      const chosenId =
        queryCam && cams.some((c) => c.camera_id === queryCam)
          ? queryCam
          : cams[0]?.camera_id ?? "";
      const frame = ing.live_frames.find((f) => f.camera_id === chosenId);
      setBgFrameB64(frame?.overlay_jpeg_b64 ?? null);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "Failed to load home cameras.");
    }
  }, [activeHomeId, accessToken]);

  useEffect(() => {
    void loadCamerasAndFrames();
  }, [loadCamerasAndFrames]);

  // Sync zones and background image when switching cameras
  useEffect(() => {
    const cam = cameras.find((c) => c.camera_id === cameraId);
    if (cam) {
      setZones(cam.zones ?? []);
      setDraftPoints([]);
      if (activeHomeId && accessToken) {
        fetchHomeLiveIngestion(activeHomeId, accessToken)
          .then((ing) => {
            const lf = ing.live_frames.find((f) => f.camera_id === cam.camera_id);
            setBgFrameB64(lf?.overlay_jpeg_b64 ?? null);
          })
          .catch(() => {});
      }
    } else if (cameraId === "__custom__") {
      setZones([]);
      setBgFrameB64(null);
    }
  }, [cameraId, cameras, activeHomeId, accessToken]);

  // Decode base64 background image into HTMLImageElement for canvas rendering
  useEffect(() => {
    if (!bgFrameB64) {
      bgImgRef.current = null;
      setBgTick((t) => t + 1);
      return;
    }
    const img = new Image();
    img.onload = () => {
      bgImgRef.current = img;
      setBgTick((t) => t + 1);
    };
    img.src = `data:image/jpeg;base64,${bgFrameB64}`;
  }, [bgFrameB64]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const w = canvas.width;
    const h = canvas.height;
    ctx.clearRect(0, 0, w, h);

    if (bgImgRef.current) {
      ctx.drawImage(bgImgRef.current, 0, 0, w, h);
      ctx.fillStyle = "rgba(11, 17, 32, 0.22)";
      ctx.fillRect(0, 0, w, h);
    } else {
      ctx.fillStyle = "#0b1324";
      ctx.fillRect(0, 0, w, h);
      ctx.strokeStyle = "#1e293b";
      ctx.lineWidth = 1;
      for (let x = 0; x <= w; x += 64) {
        ctx.beginPath();
        ctx.moveTo(x, 0);
        ctx.lineTo(x, h);
        ctx.stroke();
      }
      for (let y = 0; y <= h; y += 60) {
        ctx.beginPath();
        ctx.moveTo(0, y);
        ctx.lineTo(w, y);
        ctx.stroke();
      }
    }

    for (const z of zones) {
      const first = z.points[0];
      if (!first) continue;
      const meta = ZONE_META[z.zone_type] ?? ZONE_META.bed;
      ctx.beginPath();
      ctx.moveTo(first.x * w, first.y * h);
      for (let i = 1; i < z.points.length; i++) {
        const pt = z.points[i];
        if (pt) ctx.lineTo(pt.x * w, pt.y * h);
      }
      ctx.closePath();
      ctx.fillStyle = `${meta.color}38`;
      ctx.fill();
      ctx.strokeStyle = meta.color;
      ctx.lineWidth = 2.5;
      ctx.stroke();

      ctx.fillStyle = "#0b1120";
      ctx.fillRect(first.x * w + 4, Math.max(2, first.y * h + 2), 165, 20);
      ctx.fillStyle = "#f8fafc";
      ctx.font = "bold 12px sans-serif";
      ctx.fillText(`${z.name} (${z.zone_type})`, first.x * w + 8, Math.max(16, first.y * h + 16));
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
  }, [zones, draftPoints, selectedType, bgTick]);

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
    setStatusMsg("Inserted 4-point center rectangle preset. Click Complete Polygon to add it.");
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
    setStatusMsg(`Added '${newZone.name}' (${newZone.zone_type}). Click Save Zones below to persist.`);
  }

  async function handleProbeSnapshot() {
    if (!activeHomeId || !accessToken || !effectiveCameraId) return;
    setProbing(true);
    setStatusMsg(null);
      try {
        const res = await probeHomeCameraNow(activeHomeId, effectiveCameraId, accessToken);
        if (res.live_frame) {
          setBgFrameB64(res.live_frame.overlay_jpeg_b64);
          setStatusMsg("Loaded fresh face-blurred camera view onto canvas.");
        } else {
          setStatusMsg(
            res.last_error ||
              "No cloud snapshot available right now — click 'Live Stream (WebRTC)' above to wake the camera and capture a live room frame."
          );
        }
      } catch (err: unknown) {
        setStatusMsg(err instanceof Error ? err.message : "Failed to fetch camera snapshot.");
      } finally {
        setProbing(false);
      }
    }

  async function handleSaveAll() {
    if (!activeHomeId || !accessToken || !effectiveCameraId) {
      setStatusMsg("Select or enter a Camera ID before saving zones.");
      return;
    }
    setSaving(true);
    setStatusMsg(null);
    try {
      const res = await saveCameraZones(activeHomeId, effectiveCameraId, zones, accessToken);
      setStatusMsg(`Saved ${res.zone_count} zone(s) for ${effectiveCameraId}.`);
      await Promise.all([loadCamerasAndFrames(), refreshSession()]);
    } catch (err: unknown) {
      setStatusMsg(err instanceof Error ? err.message : "Unable to save zones.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <AuthenticatedPageGate
      pageTitle="Camera Zone Editor"
      pageDescription="Outline beds, couches, and floor doorway thresholds directly over your face-blurred camera view."
    >
      <section aria-labelledby="zones-heading">
        <div className="page-header">
          <div>
            <h1 id="zones-heading">Camera Zone Editor (Perspective-Safe Setup)</h1>
            <p className="page-subtitle">
              Home: <strong>{activeHome?.display_name}</strong> &bull; Doorways are tested strictly
              against ankle/ground-contact points (never hips)
            </p>
          </div>
          {canWrite && cameraId !== "__custom__" && effectiveCameraId && (
            <div className="inline-actions">
              {selectedCamObj?.provider === "ring_partner" && (
                <button
                  type="button"
                  id="zones-live-whep-btn"
                  className="btn btn-primary btn-sm"
                  onClick={() => setShowLiveStream((v) => !v)}
                >
                  {showLiveStream ? "Close Live Stream" : "Live Stream (WebRTC)"}
                </button>
              )}
              <button
                type="button"
                id="zones-probe-snapshot-btn"
                className="btn btn-secondary btn-sm"
                onClick={handleProbeSnapshot}
                disabled={probing}
              >
                {probing ? "Capturing..." : "Capture Cloud Snapshot"}
              </button>
            </div>
          )}
        </div>

        {showLiveStream &&
          activeHomeId &&
          accessToken &&
          selectedCamObj &&
          selectedCamObj.provider === "ring_partner" && (
            <WhepLiveStreamPanel
              homeId={activeHomeId}
              cameraId={selectedCamObj.camera_id}
              cameraName={selectedCamObj.room_name}
              accessToken={accessToken}
              onFrameIngested={(lf) => {
                setBgFrameB64(lf.overlay_jpeg_b64);
                setStatusMsg(
                  "Captured live camera frame onto canvas! You can close the live stream and draw your zones below."
                );
              }}
              onClose={() => setShowLiveStream(false)}
            />
          )}

        <div className="card">
          <div className="actions-grid two-col" style={{ marginTop: 0 }}>
            <label htmlFor="zone-camera-select">
              <span className="muted">Target Camera</span>
              <select
                id="zone-camera-select"
                className="field-input"
                value={cameraId}
                onChange={(e) => setCameraId(e.target.value)}
              >
                {cameras.map((c) => (
                  <option key={c.camera_id} value={c.camera_id}>
                    {c.room_name} ({c.camera_id}) — {c.zones.length} zone(s)
                  </option>
                ))}
                <option value="__custom__">+ Register New / Manual Camera ID...</option>
              </select>
            </label>

            {cameraId === "__custom__" ? (
              <label htmlFor="zone-custom-camera-id">
                <span className="muted">New Camera ID</span>
                <input
                  id="zone-custom-camera-id"
                  type="text"
                  className="field-input"
                  value={customCamId}
                  onChange={(e) => setCustomCamId(e.target.value)}
                  placeholder="e.g. cam_living_room"
                />
              </label>
            ) : (
              <label htmlFor="zone-type-select">
                <span className="muted">Zone Type</span>
                <select
                  id="zone-type-select"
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
            )}
          </div>

          <div className="actions-grid two-col">
            {cameraId === "__custom__" && (
              <label htmlFor="zone-type-select-custom">
                <span className="muted">Zone Type</span>
                <select
                  id="zone-type-select-custom"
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
            )}
            <label htmlFor="zone-label-input">
              <span className="muted">Zone Label</span>
              <input
                id="zone-label-input"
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
              border: "2px solid #2e405e",
              cursor: "crosshair",
              display: "block",
            }}
          />

          <fieldset
            style={{
              border: "1px solid #2e405e",
              borderRadius: 10,
              padding: "0.75rem",
              marginTop: "0.75rem",
            }}
          >
            <legend className="muted">Keyboard-Accessible Point Controls (WCAG 2.2 AA)</legend>
            <div className="actions-grid two-col" style={{ marginTop: "0.25rem" }}>
              <label htmlFor="kbd-x">
                <span className="muted">Normalized X (0.0 – 1.0)</span>
                <input
                  id="kbd-x"
                  type="number"
                  step="0.05"
                  min="0"
                  max="1"
                  className="field-input"
                  value={kbdX}
                  onChange={(e) => setKbdX(e.target.value)}
                />
              </label>
              <label htmlFor="kbd-y">
                <span className="muted">Normalized Y (0.0 – 1.0)</span>
                <input
                  id="kbd-y"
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
              <button type="button" className="btn btn-secondary btn-sm" onClick={addKeyboardPoint}>
                Add Keyboard Point
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={insertPresetRectangle}
              >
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
          <div className="card-header-row">
            <h2>Configured Zones ({zones.length})</h2>
            {canWrite && (
              <button
                type="button"
                id="save-zones-btn"
                className="btn btn-ok btn-sm"
                onClick={handleSaveAll}
                disabled={saving}
              >
                {saving ? "Saving Zones..." : "Save Zones to Camera"}
              </button>
            )}
          </div>

          {zones.length === 0 ? (
            <p className="muted" style={{ margin: 0 }}>
              No zones drawn yet. Everything outside drawn polygons defaults to open floor.
            </p>
          ) : (
            <ul className="clean-list">
              {zones.map((z) => (
                <li
                  key={z.zone_id}
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: "0.75rem",
                  }}
                >
                  <span>
                    <strong>{z.name}</strong> (<code>{z.zone_type}</code>, {z.points.length} pts)
                  </span>
                  {canWrite && (
                    <button
                      type="button"
                      className="btn btn-danger btn-sm"
                      onClick={() =>
                        setZones((prev) => prev.filter((item) => item.zone_id !== z.zone_id))
                      }
                    >
                      Remove
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}

          {statusMsg && (
            <div className="banner banner-ok" role="status" aria-live="polite" style={{ marginTop: "0.85rem", marginBottom: 0 }}>
              {statusMsg}
            </div>
          )}
        </div>
      </section>
    </AuthenticatedPageGate>
  );
}
