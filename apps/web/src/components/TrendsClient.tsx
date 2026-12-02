"use client";

import { useCallback, useEffect, useState } from "react";
import { AuthenticatedPageGate } from "@/components/AuthGateCard";
import { useAuth } from "@/context/AuthContext";
import { type HomeTrendsView, type TrendDailyPoint, fetchHomeTrends } from "@/lib/api";

function minsToClock(mins: number): string {
  const total = Math.round(mins) % 1440;
  const h = Math.floor(total / 60);
  const m = total % 60;
  const suffix = h < 12 ? "AM" : "PM";
  const h12 = h % 12 === 0 ? 12 : h % 12;
  return `${h12}:${String(m).padStart(2, "0")} ${suffix}`;
}

function MorningStartChart({ points }: { points: TrendDailyPoint[] }) {
  const withStart = points.filter((p) => p.first_activity_min !== null);
  if (withStart.length === 0) {
    return (
      <div className="frame-placeholder" style={{ minHeight: 150 }}>
        Morning start times will chart here as daily activity is recorded.
      </div>
    );
  }
  const w = 520;
  const h = 165;
  const padL = 52;
  const padR = 14;
  const padT = 16;
  const padB = 26;
  const minVal = 330; // 5:30 AM
  const maxVal = 720; // 12:00 PM
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const yFor = (m: number) => {
    const clamped = Math.max(minVal, Math.min(maxVal, m));
    return padT + ((clamped - minVal) / (maxVal - minVal)) * plotH;
  };
  const xFor = (idx: number) =>
    padL + (points.length <= 1 ? plotW / 2 : (idx / (points.length - 1)) * plotW);

  const ticks = [360, 480, 600, 720]; // 6 AM, 8 AM, 10 AM, 12 PM

  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="chart-svg" role="img" aria-label="Morning start times over period">
      {ticks.map((t) => (
        <g key={t}>
          <line
            x1={padL}
            x2={w - padR}
            y1={yFor(t)}
            y2={yFor(t)}
            stroke="var(--border)"
            strokeDasharray="3 4"
          />
          <text
            x={padL - 8}
            y={yFor(t) + 4}
            textAnchor="end"
            fontSize="10"
            fill="var(--text-dim)"
          >
            {minsToClock(t).replace(":00", "")}
          </text>
        </g>
      ))}
      {points.map((p, idx) =>
        p.first_activity_min !== null ? (
          <circle
            key={p.local_date}
            cx={xFor(idx)}
            cy={yFor(p.first_activity_min)}
            r={4.2}
            fill="var(--brand-terracotta)"
          >
            <title>
              {p.label}: {minsToClock(p.first_activity_min)}
            </title>
          </circle>
        ) : null
      )}
      <text x={padL} y={h - 6} fontSize="10" fill="var(--text-dim)">
        {points[0]?.label}
      </text>
      <text x={w - padR} y={h - 6} textAnchor="end" fontSize="10" fill="var(--text-dim)">
        {points[points.length - 1]?.label}
      </text>
    </svg>
  );
}

function OvernightBarsChart({ points }: { points: TrendDailyPoint[] }) {
  const w = 520;
  const h = 165;
  const padL = 32;
  const padR = 14;
  const padT = 16;
  const padB = 26;
  const maxTrips = Math.max(4, ...points.map((p) => p.overnight_trips));
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const barW = Math.max(4, plotW / Math.max(1, points.length) - 3);

  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="chart-svg" role="img" aria-label="Overnight trips per night">
      {[0, 2, 4].map((t) => {
        const y = padT + plotH - (t / maxTrips) * plotH;
        return (
          <g key={t}>
            <line
              x1={padL}
              x2={w - padR}
              y1={y}
              y2={y}
              stroke="var(--border)"
              strokeDasharray="3 4"
            />
            <text x={padL - 8} y={y + 4} textAnchor="end" fontSize="10" fill="var(--text-dim)">
              {t}
            </text>
          </g>
        );
      })}
      {points.map((p, idx) => {
        const bh = (p.overnight_trips / maxTrips) * plotH;
        const x = padL + (idx / Math.max(1, points.length)) * plotW;
        const y = padT + plotH - bh;
        const fill = p.overnight_trips >= 4 ? "var(--warn)" : "var(--ok)";
        return (
          <rect
            key={p.local_date}
            x={x}
            y={y}
            width={barW}
            height={Math.max(2, bh)}
            rx={2}
            fill={p.overnight_trips === 0 ? "var(--border)" : fill}
          >
            <title>
              {p.label}: {p.overnight_trips} overnight trip{p.overnight_trips === 1 ? "" : "s"}
            </title>
          </rect>
        );
      })}
      <text x={padL} y={h - 6} fontSize="10" fill="var(--text-dim)">
        {points[0]?.label}
      </text>
      <text x={w - padR} y={h - 6} textAnchor="end" fontSize="10" fill="var(--text-dim)">
        {points[points.length - 1]?.label}
      </text>
    </svg>
  );
}

function DailyActivityAreaChart({ points }: { points: TrendDailyPoint[] }) {
  const w = 520;
  const h = 165;
  const padL = 36;
  const padR = 14;
  const padT = 16;
  const padB = 26;
  const maxVal = Math.max(5, ...points.map((p) => p.activity_events));
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const coords = points.map((p, idx) => {
    const x = padL + (points.length <= 1 ? plotW / 2 : (idx / (points.length - 1)) * plotW);
    const y = padT + plotH - (p.activity_events / maxVal) * plotH;
    return { x, y, p };
  });

  const linePath = coords
    .map((c, idx) => `${idx === 0 ? "M" : "L"} ${c.x.toFixed(1)} ${c.y.toFixed(1)}`)
    .join(" ");
  const areaPath =
    coords.length > 0
      ? `${linePath} L ${coords[coords.length - 1]!.x.toFixed(1)} ${(padT + plotH).toFixed(1)} L ${coords[0]!.x.toFixed(1)} ${(padT + plotH).toFixed(1)} Z`
      : "";

  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="chart-svg" role="img" aria-label="Daily observed movement">
      <line x1={padL} x2={w - padR} y1={padT + plotH} y2={padT + plotH} stroke="var(--border)" />
      {areaPath && <path d={areaPath} fill="var(--ok-bg)" opacity={0.85} />}
      {linePath && (
        <path d={linePath} fill="none" stroke="var(--ok)" strokeWidth={2.4} strokeLinejoin="round" />
      )}
      <text x={padL} y={h - 6} fontSize="10" fill="var(--text-dim)">
        {points[0]?.label}
      </text>
      <text x={w - padR} y={h - 6} textAnchor="end" fontSize="10" fill="var(--text-dim)">
        {points[points.length - 1]?.label}
      </text>
    </svg>
  );
}

function WalkingSpeedChart({
  points,
  baseline,
}: {
  points: TrendDailyPoint[];
  baseline: number | null | undefined;
}) {
  const withSpeed = points.filter((p) => p.avg_gait_speed_m_s !== null);
  if (withSpeed.length === 0) {
    return (
      <div className="frame-placeholder" style={{ minHeight: 150 }}>
        Walking speed (m/s) charts automatically once cameras observe upright walking bouts.
      </div>
    );
  }
  const w = 520;
  const h = 165;
  const padL = 44;
  const padR = 14;
  const padT = 16;
  const padB = 26;
  const maxSpeed = Math.max(1.4, ...withSpeed.map((p) => p.avg_gait_speed_m_s ?? 0));
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const yFor = (s: number) => padT + plotH - (Math.min(maxSpeed, Math.max(0, s)) / maxSpeed) * plotH;
  const xFor = (idx: number) =>
    padL + (points.length <= 1 ? plotW / 2 : (idx / (points.length - 1)) * plotW);

  const validCoords = points
    .map((p, idx) =>
      p.avg_gait_speed_m_s !== null
        ? { x: xFor(idx), y: yFor(p.avg_gait_speed_m_s), p }
        : null
    )
    .filter((v): v is { x: number; y: number; p: TrendDailyPoint } => v !== null);

  const linePath = validCoords
    .map((c, i) => `${i === 0 ? "M" : "L"} ${c.x.toFixed(1)} ${c.y.toFixed(1)}`)
    .join(" ");

  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="chart-svg" role="img" aria-label="Walking speed trend in meters per second">
      {[0.4, 0.8, 1.2].map((t) => (
        <g key={t}>
          <line
            x1={padL}
            x2={w - padR}
            y1={yFor(t)}
            y2={yFor(t)}
            stroke="var(--border)"
            strokeDasharray="3 4"
          />
          <text x={padL - 8} y={yFor(t) + 4} textAnchor="end" fontSize="10" fill="var(--text-dim)">
            {t.toFixed(1)}
          </text>
        </g>
      ))}
      {baseline !== null && baseline !== undefined && baseline > 0 && (
        <line
          x1={padL}
          x2={w - padR}
          y1={yFor(baseline)}
          y2={yFor(baseline)}
          stroke="var(--text-dim)"
          strokeDasharray="5 5"
          strokeWidth={1.5}
        />
      )}
      {linePath && (
        <path
          d={linePath}
          fill="none"
          stroke="var(--brand-terracotta)"
          strokeWidth={2.4}
          strokeLinejoin="round"
        />
      )}
      {validCoords.map((c) => (
        <circle
          key={c.p.local_date}
          cx={c.x}
          cy={c.y}
          r={4}
          fill="var(--brand-terracotta)"
        >
          <title>
            {c.p.label}: {c.p.avg_gait_speed_m_s?.toFixed(2)} m/s
          </title>
        </circle>
      ))}
      <text x={padL} y={h - 6} fontSize="10" fill="var(--text-dim)">
        {points[0]?.label}
      </text>
      <text x={w - padR} y={h - 6} textAnchor="end" fontSize="10" fill="var(--text-dim)">
        {points[points.length - 1]?.label}
      </text>
    </svg>
  );
}

export function TrendsClient() {
  const { activeHomeId, activeHome, accessToken } = useAuth();
  const [days, setDays] = useState<7 | 28 | 56>(56);
  const [data, setData] = useState<HomeTrendsView | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadTrends = useCallback(async () => {
    if (!activeHomeId || !accessToken) return;
    setLoading(true);
    setError(null);
    try {
      const res = await fetchHomeTrends(activeHomeId, accessToken, days);
      setData(res);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Unable to load routine trends.");
    } finally {
      setLoading(false);
    }
  }, [activeHomeId, accessToken, days]);

  useEffect(() => {
    void loadTrends();
  }, [loadTrends]);

  const mob = data?.mobility_summary;

  return (
    <AuthenticatedPageGate
      pageTitle="Changes Over Time"
      pageDescription="Multi-week routine patterns, passive pose mobility trends, and printable Doctor's-Visit Summary."
    >
      <section aria-labelledby="trends-heading">
        <div className="page-header no-print">
          <div>
            <span className="page-eyebrow">Changes Over Time</span>
            <h1 id="trends-heading">Patterns across weeks</h1>
            <p className="page-subtitle">
              <strong>{activeHome?.display_name}</strong> &mdash; Notice gradual shifts in
              mornings, nights, walking pace, and daytime movement that are easy to miss day to day.
            </p>
          </div>
          <div className="inline-actions">
            <div className="segmented-tabs" style={{ marginBottom: 0 }}>
              {([7, 28, 56] as const).map((d) => (
                <button
                  key={d}
                  type="button"
                  className={`segmented-tab ${days === d ? "segmented-tab-active" : ""}`}
                  onClick={() => setDays(d)}
                >
                  {d === 56 ? "8 Weeks" : `${d} Days`}
                </button>
              ))}
            </div>
            <button
              type="button"
              id="trends-print-btn"
              className="btn btn-primary btn-sm btn-pill"
              onClick={() => window.print()}
            >
              Print Doctor&apos;s Summary
            </button>
          </div>
        </div>

        {error && (
          <div className="banner banner-danger" role="alert">
            {error}
          </div>
        )}

        {loading && !data ? (
          <div className="card">Loading multi-week patterns...</div>
        ) : data ? (
          <>
            {/* Plain-Language Observations */}
            <div className="two-col-layout no-print" style={{ marginBottom: "1.25rem" }}>
              {data.observations.map((obs) => (
                <article key={obs.id} className="card" style={{ marginBottom: 0 }}>
                  <div className="card-header-row" style={{ marginBottom: "0.45rem" }}>
                    <span className="small-dim" style={{ fontWeight: 700, textTransform: "uppercase" }}>
                      {obs.category}
                    </span>
                    <span
                      className={`status-badge ${
                        obs.severity === "attention"
                          ? "status-danger"
                          : obs.severity === "noteworthy"
                            ? "status-warn"
                            : "status-ok"
                      }`}
                    >
                      {obs.severity === "attention"
                        ? "Worth discussing"
                        : obs.severity === "noteworthy"
                          ? "Shift noticed"
                          : "Steady"}
                    </span>
                  </div>
                  <h2 style={{ margin: "0 0 0.35rem", fontSize: "1.25rem" }}>{obs.title}</h2>
                  <p className="muted" style={{ margin: 0 }}>
                    {obs.summary}
                  </p>
                </article>
              ))}
            </div>

            {/* Phase 2: Passive Pose Mobility Section (CPU-only, zero biometrics) */}
            <div className="card no-print" style={{ marginBottom: "1.35rem" }}>
              <div className="card-header-row">
                <div>
                  <span className="page-eyebrow">
                    Gentle Mobility Trends (No Wearables &bull; No Facial Recognition)
                  </span>
                  <h2 style={{ margin: 0 }}>Walking Pace, Chair Rises &amp; Balance Support</h2>
                </div>
                {mob?.avg_gait_speed_m_s !== null && mob?.avg_gait_speed_m_s !== undefined && (
                  <span
                    className={`status-badge ${
                      (mob.gait_change_pct ?? 0) <= -15 ? "status-warn" : "status-ok"
                    }`}
                  >
                    {mob.avg_gait_speed_m_s.toFixed(2)} m/s avg
                  </span>
                )}
              </div>

              <div className="two-col-layout" style={{ alignItems: "center" }}>
                <div>
                  <WalkingSpeedChart
                    points={data.daily_points}
                    baseline={mob?.baseline_gait_speed_m_s}
                  />
                  <div className="small-dim" style={{ marginTop: "0.35rem" }}>
                    Solid line: daily walking pace (m/s) &bull; Dashed line: prior baseline
                  </div>
                </div>
                <div className="metric-grid" style={{ marginTop: 0 }}>
                  <div className="metric-box">
                    <div className="small-dim">Walking Pace</div>
                    <div className="metric-value">
                      {mob?.avg_gait_speed_m_s !== null && mob?.avg_gait_speed_m_s !== undefined
                        ? `${mob.avg_gait_speed_m_s.toFixed(2)} m/s`
                        : "—"}
                    </div>
                  </div>
                  <div className="metric-box">
                    <div className="small-dim">Chair Rises</div>
                    <div className="metric-value">
                      {mob?.total_sit_to_stand ?? 0}
                      {mob?.avg_sit_to_stand_sec ? (
                        <span className="small-dim"> ({mob.avg_sit_to_stand_sec.toFixed(1)}s)</span>
                      ) : null}
                    </div>
                  </div>
                  <div className="metric-box">
                    <div className="small-dim">Support / Leaning</div>
                    <div className="metric-value">{mob?.total_support_leaning ?? 0}</div>
                  </div>
                  <div className="metric-box">
                    <div className="small-dim">Active Min / Day</div>
                    <div className="metric-value">{mob?.avg_active_minutes_per_day ?? 0}m</div>
                  </div>
                </div>
              </div>
            </div>

            {/* Visual Charts */}
            <div className="three-col-grid no-print" style={{ marginBottom: "1.5rem" }}>
              <div className="chart-card">
                <h3 style={{ margin: "0 0 0.2rem", fontSize: "1.08rem" }}>Morning Start Times</h3>
                <p className="small-dim" style={{ margin: "0 0 0.75rem" }}>
                  First observed morning activity each day
                </p>
                <MorningStartChart points={data.daily_points} />
              </div>

              <div className="chart-card">
                <h3 style={{ margin: "0 0 0.2rem", fontSize: "1.08rem" }}>Overnight Trips</h3>
                <p className="small-dim" style={{ margin: "0 0 0.75rem" }}>
                  Amber bars indicate 4+ trips in a single night
                </p>
                <OvernightBarsChart points={data.daily_points} />
              </div>

              <div className="chart-card">
                <h3 style={{ margin: "0 0 0.2rem", fontSize: "1.08rem" }}>Daytime Movement</h3>
                <p className="small-dim" style={{ margin: "0 0 0.75rem" }}>
                  Active room moments observed per day
                </p>
                <DailyActivityAreaChart points={data.daily_points} />
              </div>
            </div>

            {/* Printable 8-Week Doctor's-Visit Summary */}
            <article className="card-elevated" aria-labelledby="doc-summary-heading">
              <div className="card-header-row">
                <div>
                  <span className="page-eyebrow">Appointment Prep Brief</span>
                  <h2 id="doc-summary-heading" style={{ margin: 0, fontSize: "1.5rem" }}>
                    Doctor&apos;s-Visit Summary &bull; {data.doctor_summary.period_label}
                  </h2>
                </div>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm btn-pill no-print"
                  onClick={() => window.print()}
                >
                  Print / Save PDF
                </button>
              </div>
              <p className="muted" style={{ marginTop: 0 }}>
                Bring concrete multi-week home observations into your next appointment instead of
                trying to recall eight weeks from memory.
              </p>

              <div className="metric-grid" style={{ marginBottom: "1.25rem" }}>
                <div className="metric-box">
                  <div className="small-dim">Avg Morning Start</div>
                  <div className="metric-value">
                    {data.doctor_summary.metrics.avg_morning_start_label}
                  </div>
                </div>
                <div className="metric-box">
                  <div className="small-dim">Overnight Avg / Night</div>
                  <div className="metric-value">
                    {data.doctor_summary.metrics.avg_overnight_trips} trips
                  </div>
                </div>
                <div className="metric-box">
                  <div className="small-dim">Falls / Near-Misses</div>
                  <div className="metric-value">
                    {data.doctor_summary.metrics.incident_count} /{" "}
                    {data.doctor_summary.metrics.near_miss_count}
                  </div>
                </div>
                <div className="metric-box">
                  <div className="small-dim">Caregiver Visits</div>
                  <div className="metric-value">
                    {data.doctor_summary.metrics.caregiver_visit_count}
                  </div>
                </div>
              </div>

              <h3 style={{ marginBottom: "0.5rem" }}>Key Observations</h3>
              <ul className="clean-list" style={{ marginBottom: "1.1rem" }}>
                {data.doctor_summary.highlights.map((h) => (
                  <li key={h}>{h}</li>
                ))}
              </ul>

              {data.doctor_summary.recent_notable_events.length > 0 && (
                <>
                  <h3 style={{ marginBottom: "0.5rem" }}>Notable Safety &amp; Routine Events</h3>
                  <ul className="clean-list" style={{ marginBottom: "1.1rem" }}>
                    {data.doctor_summary.recent_notable_events.map((ev, idx) => (
                      <li key={`${ev.date}-${idx}`}>
                        <strong className="tabular-nums">{ev.date}</strong> &bull; {ev.kind}:{" "}
                        {ev.summary}
                      </li>
                    ))}
                  </ul>
                </>
              )}

              <div className="banner banner-warn" style={{ marginBottom: 0 }}>
                <strong>General-Wellness Note:</strong> {data.doctor_summary.disclaimer}
              </div>
            </article>
          </>
        ) : null}
      </section>
    </AuthenticatedPageGate>
  );
}
