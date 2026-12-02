"use client";

import { useState } from "react";

const ASK_DEMOS = [
  {
    q: "Was there any activity last night?",
    a: "Ordinary night — 1 brief trip at 2:15 AM in the Hallway (4 minutes), then quiet until morning. Nothing needed to wake you.",
    grounding: "Structured telemetry · Zero video egress",
    moments: ["2:15 AM · Front Hallway · Brief movement", "2:19 AM · Quiet resumed"],
    tone: "ok" as const,
  },
  {
    q: "Was the caregiver here this morning?",
    a: "Yes — a non-biometric visit was logged from 9:58 AM to 11:52 AM (114 min, on schedule) with 2 people present in shared rooms.",
    grounding: "Non-biometric doorway & occupancy log",
    moments: ["9:58 AM · Caregiver arrived", "11:52 AM · Visit ended (114 min)"],
    tone: "ok" as const,
  },
  {
    q: "Has activity started this morning?",
    a: "Yes — up for the day at 7:42 AM in the Kitchen and active in the Living Room at 9:15 AM. Right now, normal at-home monitoring is active.",
    grounding: "Structured telemetry · Zero video egress",
    moments: ["7:42 AM · Up for the day (Kitchen)", "9:15 AM · Active in Living Room"],
    tone: "ok" as const,
  },
  {
    q: "Did they nap in the bedroom?",
    a: "I can't tell — there isn't a camera in the bedroom, and HearthGuard never guesses about private rooms it cannot see.",
    grounding: "Honest blind-spot transparency",
    moments: ["Covered rooms: Living Room, Kitchen, Front Hallway"],
    tone: "warn" as const,
  },
];

export function MotionVsStoryComparison() {
  const [view, setView] = useState<"compare" | "before" | "after">("compare");

  return (
    <div>
      <div className="segmented-tabs" role="tablist" aria-label="Compare notifications">
        <button
          type="button"
          role="tab"
          aria-selected={view === "compare"}
          className={`segmented-tab ${view === "compare" ? "segmented-tab-active" : ""}`}
          onClick={() => setView("compare")}
        >
          Side by side
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={view === "before"}
          className={`segmented-tab ${view === "before" ? "segmented-tab-active" : ""}`}
          onClick={() => setView("before")}
        >
          Raw camera pings
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={view === "after"}
          className={`segmented-tab ${view === "after" ? "segmented-tab-active" : ""}`}
          onClick={() => setView("after")}
        >
          With HearthGuard
        </button>
      </div>

      <div className={view === "compare" ? "two-col-layout" : ""}>
        {(view === "compare" || view === "before") && (
          <div className="card-tint" style={{ marginBottom: 0 }}>
            <div className="card-header-row">
              <h3>Without HearthGuard</h3>
              <span className="status-badge">5 motion pings in 4 min</span>
            </div>
            <div className="ping-stack">
              {[
                { room: "Living Room", time: "Now", text: "There is a person at Living Room" },
                { room: "Kitchen", time: "1m ago", text: "There is motion at Kitchen" },
                { room: "Living Room", time: "2m ago", text: "There is a person at Living Room" },
                { room: "Hallway", time: "3m ago", text: "There is motion at Hallway" },
                { room: "Living Room", time: "4m ago", text: "There is motion at Living Room" },
              ].map((p, idx) => (
                <div key={idx} className="ping-row">
                  <div>
                    <strong>{p.room}</strong>
                    <div className="small-dim">{p.text}</div>
                  </div>
                  <span className="small-dim tabular-nums">{p.time}</span>
                </div>
              ))}
            </div>
            <p className="small-dim" style={{ marginTop: "0.85rem", marginBottom: 0 }}>
              Every alert looks identical. Families mute notifications within a week — and miss the
              one afternoon someone stays on the floor after the clip ends.
            </p>
          </div>
        )}

        {(view === "compare" || view === "after") && (
          <div className="card-elevated" style={{ marginBottom: 0 }}>
            <div className="card-header-row">
              <h3>With HearthGuard</h3>
              <span className="status-badge status-ok">Quiet until it matters</span>
            </div>

            <div className="banner banner-danger" style={{ marginBottom: "0.85rem" }}>
              <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem" }}>
                <strong>Possible fall in Living Room</strong>
                <span className="small-dim tabular-nums" style={{ color: "inherit" }}>
                  2:41 PM
                </span>
              </div>
              <p style={{ margin: "0.35rem 0 0", fontSize: "0.92rem" }}>
                Person remained on the floor for 18 seconds in open floor area. Face-blurred frame
                ready to review — escalating through family contact ladder until acknowledged.
              </p>
            </div>

            <div className="banner banner-ok" style={{ marginBottom: 0 }}>
              <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem" }}>
                <strong>Evening Reassurance · 8:00 PM</strong>
                <span className="small-dim tabular-nums" style={{ color: "inherit" }}>
                  1 daily read
                </span>
              </div>
              <p style={{ margin: "0.35rem 0 0", fontSize: "0.92rem" }}>
                Up for the day around 7:42 AM, caregiver visited 10:00–11:55 AM, calm evening in the
                Living Room. Nothing unusual needed your attention.
              </p>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

export function AskDemoShowcase() {
  const [activeIdx, setActiveIdx] = useState(0);
  const current = ASK_DEMOS[activeIdx] ?? ASK_DEMOS[0];

  return (
    <div className="card-elevated" style={{ marginBottom: 0 }}>
      <span className="page-eyebrow">Interactive Preview</span>
      <h3 style={{ marginTop: 0, marginBottom: "0.5rem", fontSize: "1.35rem" }}>
        Don&apos;t sit with the worry. Ask what happened.
      </h3>
      <p className="muted" style={{ marginTop: 0 }}>
        Tap a question below to see how Ask HearthGuard answers directly from private structured
        room activity — with zero video sent to third-party chatbots.
      </p>

      <div className="prompt-chips" style={{ marginBottom: "1.1rem" }}>
        {ASK_DEMOS.map((item, idx) => (
          <button
            key={item.q}
            type="button"
            className="prompt-chip"
            style={
              idx === activeIdx
                ? {
                    borderColor: "var(--brand-terracotta)",
                    background: "var(--brand-terracotta-soft)",
                    color: "var(--brand-terracotta)",
                  }
                : undefined
            }
            onClick={() => setActiveIdx(idx)}
          >
            &ldquo;{item.q}&rdquo;
          </button>
        ))}
      </div>

      {current && (
        <div style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
          <div className="ask-bubble-user">{current.q}</div>
          <div className="ask-bubble-assistant">
            <div className="card-header-row" style={{ marginBottom: "0.45rem" }}>
              <span
                className={`status-badge ${current.tone === "ok" ? "status-ok" : "status-warn"}`}
              >
                {current.grounding}
              </span>
            </div>
            <p style={{ margin: "0 0 0.75rem", fontSize: "1rem", fontWeight: 500 }}>{current.a}</p>
            <div className="inline-actions">
              {current.moments.map((m) => (
                <span key={m} className="code-chip">
                  {m}
                </span>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

export function WholeHomeSavingsCalculator() {
  const [cameras, setCameras] = useState(3);
  const perCameraCompetitor = cameras * 19;
  const hearthguardFlat = 14.99;
  const monthlySavings = Math.max(0, perCameraCompetitor - hearthguardFlat);
  const yearlySavings = Math.round(monthlySavings * 12);

  return (
    <div className="card-elevated">
      <div className="card-header-row">
        <div>
          <span className="page-eyebrow">Whole-Home Economics</span>
          <h2 style={{ margin: 0 }}>Compare flat whole-home pricing vs. per-camera apps</h2>
        </div>
        <span className="status-badge status-ok tabular-nums">
          Save ~${yearlySavings}/year
        </span>
      </div>

      <label htmlFor="calc-cameras" style={{ display: "block", marginBottom: "1rem" }}>
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            marginBottom: "0.4rem",
          }}
        >
          <span className="muted">Cameras in your loved one&apos;s home</span>
          <strong className="tabular-nums" style={{ fontSize: "1.15rem" }}>
            {cameras} camera{cameras === 1 ? "" : "s"}
          </strong>
        </div>
        <input
          id="calc-cameras"
          type="range"
          min={1}
          max={8}
          value={cameras}
          onChange={(e) => setCameras(Number(e.target.value))}
          style={{ width: "100%", accentColor: "var(--brand-terracotta)", cursor: "pointer" }}
        />
      </label>

      <div className="two-col-layout">
        <div className="metric-box" style={{ borderColor: "var(--brand-terracotta-border)" }}>
          <div className="small-dim">HearthGuard Whole-Home (up to 8 cams)</div>
          <div className="metric-value" style={{ color: "var(--brand-terracotta)" }}>
            $14.99 / mo
          </div>
          <div className="small-dim">Flat rate &bull; All family contacts included</div>
        </div>
        <div className="metric-box">
          <div className="small-dim">Typical per-camera app ($19/cam/mo)</div>
          <div className="metric-value">${perCameraCompetitor.toFixed(0)} / mo</div>
          <div className="small-dim">
            You keep ${monthlySavings.toFixed(2)}/mo (${yearlySavings}/yr)
          </div>
        </div>
      </div>
    </div>
  );
}
