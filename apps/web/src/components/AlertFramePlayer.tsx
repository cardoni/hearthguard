"use client";

import { useCallback, useEffect, useState } from "react";
import type { IncidentFrameMeta } from "@/lib/api";
import { formatDownTierLabel } from "@/lib/humanize";

interface AlertFramePlayerProps {
  framesB64: string[];
  frameMetadata?: IncidentFrameMeta[];
  roomName: string;
  downTier: string;
  detectionSummary?: string;
  createdAtMs: number;
}

type PlaybackSpeed = 0.5 | 1 | 2;

const SPEED_INTERVAL_MS: Record<PlaybackSpeed, number> = {
  0.5: 900,
  1: 450,
  2: 220,
};

function formatPhaseBadge(phase?: string): { label: string; cls: string } {
  switch (phase) {
    case "before_alert":
      return { label: "Before alert", cls: "status-badge" };
    case "descent_detected":
      return { label: "Rapid descent", cls: "status-badge status-warn" };
    case "on_floor":
      return { label: "On floor", cls: "status-badge status-danger" };
    case "alert_confirmed":
      return { label: "Alert confirmed", cls: "status-badge status-danger" };
    case "stood_back_up":
      return { label: "Stood back up", cls: "status-badge status-ok" };
    default:
      return { label: "Captured frame", cls: "status-badge" };
  }
}

export function AlertFramePlayer({
  framesB64,
  frameMetadata = [],
  roomName,
  downTier,
  detectionSummary,
  createdAtMs,
}: AlertFramePlayerProps) {
  const frameCount = framesB64.length;
  const [frameIndex, setFrameIndex] = useState(0);
  const [isPlaying, setIsPlaying] = useState(false);
  const [speed, setSpeed] = useState<PlaybackSpeed>(1);
  const [showDetectionBox, setShowDetectionBox] = useState(true);

  // Reset cleanly when switching between alerts; auto-start playback when multiple frames exist
  // unless the user prefers reduced motion.
  useEffect(() => {
    setFrameIndex(0);
    if (frameCount <= 1) {
      setIsPlaying(false);
      return;
    }
    const reducedMotion =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    setIsPlaying(!reducedMotion);
  }, [framesB64, frameCount]);

  useEffect(() => {
    if (!isPlaying || frameCount <= 1) return;
    const intervalId = window.setInterval(() => {
      setFrameIndex((prev) => (prev + 1) % frameCount);
    }, SPEED_INTERVAL_MS[speed]);
    return () => window.clearInterval(intervalId);
  }, [isPlaying, frameCount, speed]);

  const stepPrev = useCallback(() => {
    setIsPlaying(false);
    setFrameIndex((prev) => (prev > 0 ? prev - 1 : Math.max(0, frameCount - 1)));
  }, [frameCount]);

  const stepNext = useCallback(() => {
    setIsPlaying(false);
    setFrameIndex((prev) => (frameCount > 0 ? (prev + 1) % frameCount : 0));
  }, [frameCount]);

  const togglePlay = useCallback(() => {
    if (frameCount <= 1) return;
    setIsPlaying((p) => !p);
  }, [frameCount]);

  if (frameCount === 0) {
    return (
      <div className="frame-placeholder">
        <span>No face-blurred frames attached (or 30-day retention period expired).</span>
      </div>
    );
  }

  const safeIdx = Math.min(frameIndex, frameCount - 1);
  const currentFrame = framesB64[safeIdx];
  const meta: IncidentFrameMeta | undefined = frameMetadata[safeIdx];
  const phase = formatPhaseBadge(meta?.phase);
  const hasBbox = Boolean(meta?.bbox);
  const frameTimeMs = meta?.timestamp_ms ?? createdAtMs;
  const formattedTime = new Date(frameTimeMs).toLocaleTimeString([], {
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  });
  const offsetLabel =
    typeof meta?.offset_sec === "number" ? `+${meta.offset_sec.toFixed(1)}s` : null;

  return (
    <div
      className="alert-player"
      tabIndex={0}
      aria-label={`Alert frame playback for ${roomName}, ${frameCount} face-blurred frames`}
      onKeyDown={(e) => {
        if (e.key === " ") {
          e.preventDefault();
          togglePlay();
        } else if (e.key === "ArrowLeft") {
          e.preventDefault();
          stepPrev();
        } else if (e.key === "ArrowRight") {
          e.preventDefault();
          stepNext();
        }
      }}
      style={{
        borderRadius: 14,
        border: "1px solid var(--border-subtle)",
        background: "var(--surface-soft)",
        padding: "0.9rem",
      }}
    >
      {/* What was detected banner */}
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          justifyContent: "space-between",
          gap: "0.5rem",
          marginBottom: "0.65rem",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: "0.5rem", flexWrap: "wrap" }}>
          <span className={phase.cls}>{phase.label}</span>
          <strong style={{ fontSize: "0.92rem" }}>{formatDownTierLabel(downTier)}</strong>
          <span className="small-dim">&bull; Faces blurred</span>
        </div>
        <span className="small-dim tabular-nums">
          Frame <strong>{safeIdx + 1}</strong> of <strong>{frameCount}</strong> &bull;{" "}
          {formattedTime}
          {offsetLabel ? ` (${offsetLabel})` : ""}
        </span>
      </div>

      {/* Detection explanation callout */}
      {(detectionSummary || meta?.caption) && (
        <div
          style={{
            padding: "0.6rem 0.85rem",
            borderRadius: 10,
            background: "var(--surface-card)",
            border: "1px solid var(--border-subtle)",
            marginBottom: "0.7rem",
            fontSize: "0.88rem",
            lineHeight: 1.45,
          }}
        >
          <div>
            <strong>What was detected:</strong>{" "}
            {meta?.caption || detectionSummary}
          </div>
          {detectionSummary && meta?.caption && detectionSummary !== meta.caption && (
            <div className="small-dim" style={{ marginTop: "0.2rem" }}>
              {detectionSummary}
            </div>
          )}
        </div>
      )}

      {/* Stage with optional detection highlight box */}
      <div
        style={{
          position: "relative",
          borderRadius: 12,
          overflow: "hidden",
          background: "#1c1917",
        }}
      >
        <img
          className="frame-img"
          src={`data:image/jpeg;base64,${currentFrame}`}
          alt={`Face-blurred alert frame ${safeIdx + 1} of ${frameCount} in ${roomName}${
            meta?.caption ? `: ${meta.caption}` : ""
          }`}
          style={{ display: "block", width: "100%", borderRadius: 0 }}
        />

        {showDetectionBox && meta?.bbox && (
          <svg
            viewBox="0 0 100 100"
            preserveAspectRatio="none"
            aria-hidden="true"
            style={{
              position: "absolute",
              inset: 0,
              width: "100%",
              height: "100%",
              pointerEvents: "none",
            }}
          >
            <rect
              x={meta.bbox.x1 * 100}
              y={meta.bbox.y1 * 100}
              width={Math.max(1, (meta.bbox.x2 - meta.bbox.x1) * 100)}
              height={Math.max(1, (meta.bbox.y2 - meta.bbox.y1) * 100)}
              fill="rgba(196, 97, 63, 0.14)"
              stroke="#e07a5f"
              strokeWidth="0.7"
              strokeDasharray="2 1"
              rx="1"
            />
          </svg>
        )}

        {/* Floating timestamp & phase pill */}
        <div
          style={{
            position: "absolute",
            left: "0.65rem",
            bottom: "0.65rem",
            padding: "0.25rem 0.6rem",
            borderRadius: 999,
            background: "rgba(28, 25, 23, 0.78)",
            color: "#faf8f4",
            fontSize: "0.78rem",
            fontWeight: 600,
            backdropFilter: "blur(6px)",
          }}
        >
          {roomName} &bull; {phase.label}
          {typeof meta?.torso_angle_deg === "number"
            ? ` · ${Math.round(meta.torso_angle_deg)}° torso`
            : ""}
        </div>
      </div>

      {/* Playback controls */}
      {frameCount > 1 && (
        <div style={{ marginTop: "0.8rem" }}>
          {/* Timeline scrubber */}
          <div style={{ display: "flex", alignItems: "center", gap: "0.65rem", marginBottom: "0.6rem" }}>
            <input
              type="range"
              aria-label="Scrub captured alert frames"
              min={0}
              max={frameCount - 1}
              step={1}
              value={safeIdx}
              onChange={(e) => {
                setIsPlaying(false);
                setFrameIndex(Number(e.target.value));
              }}
              style={{ flex: 1, accentColor: "var(--brand-terracotta)", cursor: "pointer" }}
            />
          </div>

          {/* Transport buttons + speed + detection box toggle */}
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              justifyContent: "space-between",
              gap: "0.5rem",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: "0.45rem", flexWrap: "wrap" }}>
              <button
                type="button"
                className="btn btn-primary btn-sm btn-pill"
                onClick={togglePlay}
                aria-label={isPlaying ? "Pause alert replay" : "Play alert replay"}
              >
                {isPlaying ? "Pause Replay" : "Play Frames"}
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-sm btn-pill"
                onClick={stepPrev}
                aria-label="Previous frame"
              >
                &larr; Prev
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-sm btn-pill"
                onClick={stepNext}
                aria-label="Next frame"
              >
                Next &rarr;
              </button>
            </div>

            <div style={{ display: "flex", alignItems: "center", gap: "0.45rem", flexWrap: "wrap" }}>
              <span className="small-dim">Speed:</span>
              {([0.5, 1, 2] as const).map((spd) => (
                <button
                  key={spd}
                  type="button"
                  className={`btn btn-sm btn-pill ${speed === spd ? "btn-primary" : "btn-ghost"}`}
                  onClick={() => setSpeed(spd)}
                  style={{ minWidth: 44, padding: "0.25rem 0.55rem" }}
                >
                  {spd}x
                </button>
              ))}
              {hasBbox && (
                <button
                  type="button"
                  className={`btn btn-sm btn-pill ${showDetectionBox ? "btn-secondary" : "btn-ghost"}`}
                  onClick={() => setShowDetectionBox((v) => !v)}
                >
                  {showDetectionBox ? "Hide Box" : "Show Box"}
                </button>
              )}
            </div>
          </div>

          {/* Clickable filmstrip */}
          <div
            role="list"
            aria-label="Captured frame thumbnails"
            style={{
              display: "flex",
              gap: "0.4rem",
              overflowX: "auto",
              paddingTop: "0.7rem",
              paddingBottom: "0.15rem",
            }}
          >
            {framesB64.map((b64, idx) => {
              const active = idx === safeIdx;
              const fMeta = frameMetadata[idx];
              return (
                <button
                  key={idx}
                  type="button"
                  role="listitem"
                  aria-label={`Jump to frame ${idx + 1}${fMeta?.phase ? ` (${fMeta.phase})` : ""}`}
                  onClick={() => {
                    setIsPlaying(false);
                    setFrameIndex(idx);
                  }}
                  style={{
                    flex: "0 0 auto",
                    padding: 0,
                    borderRadius: 8,
                    overflow: "hidden",
                    border: active
                      ? "2px solid var(--brand-terracotta)"
                      : "2px solid transparent",
                    opacity: active ? 1 : 0.72,
                    cursor: "pointer",
                    background: "#1c1917",
                    width: 72,
                    height: 46,
                    position: "relative",
                  }}
                >
                  <img
                    src={`data:image/jpeg;base64,${b64}`}
                    alt=""
                    style={{ width: "100%", height: "100%", objectFit: "cover", display: "block" }}
                  />
                  <span
                    style={{
                      position: "absolute",
                      right: 3,
                      bottom: 2,
                      fontSize: "0.65rem",
                      fontWeight: 700,
                      color: "#fff",
                      background: "rgba(0,0,0,0.65)",
                      padding: "0 3px",
                      borderRadius: 4,
                    }}
                  >
                    {idx + 1}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
