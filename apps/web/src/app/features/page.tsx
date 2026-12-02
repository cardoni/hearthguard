import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = {
  title: "Features",
  description:
    "Explore HearthGuard's fall & long-lie detection, night awareness, Ask HearthGuard, daily summaries, caregiver visibility, and 8-week trends.",
};

const FEATURES = [
  {
    badge: "Urgent Safety",
    badgeClass: "status-danger",
    title: "Fall & Long-Lie Detection (Not Just Motion Clips)",
    body: "Motion-clip apps stop looking once a short recording ends. HearthGuard combines live room checking with two-tier floor persistence, perspective-safe bed/couch zones, and blind-spot disappearance tracking so motionless long lies are never missed.",
    highlights: [
      "Sequential family escalation ladder across push, SMS, and voice DTMF calls",
      "POST-only signed alert links so SMS previews never auto-dismiss an emergency",
      "Clear 'appeared to stand back up' movement updates while keeping alerts open until confirmed",
    ],
  },
  {
    badge: "Night Awareness",
    badgeClass: "status-warn",
    title: "Quiet Overnight Story — With Real-Time Escalation When Needed",
    body: "Ordinary 2:15 AM trips to the kitchen wait politely for the morning summary. When a night breaks the pattern — 4+ trips, extended time out of bed, bathroom dwell, or an unexpected 2 AM front door — HearthGuard reaches you right away.",
    highlights: [
      "Configurable quiet night window and restlessness threshold",
      "Works from hallway or shared-room cameras — no bedroom camera required",
      "Morning Overnight Story summarizes every trip and duration in one glance",
    ],
  },
  {
    badge: "Ask HearthGuard",
    badgeClass: "status-brand",
    title: "Ask What Happened in Plain English",
    body: "Ask whether activity started on time, how last night went, when the caregiver arrived, or whether anything was flagged this week. Answers cite the exact timeline moments and stay 100% honest about rooms without cameras.",
    highlights: [
      "Zero external video egress by default — answers directly from structured room activity",
      "Attaches face-blurred snapshots when relevant",
      "Optional opt-in face-blurred visual scene Q&A (meals, stove) on our Phase 2 roadmap",
    ],
  },
  {
    badge: "Changes Over Time",
    badgeClass: "status-ok",
    title: "Multi-Week Routine Trends & 8-Week Doctor's-Visit Summary",
    body: "Gradual shifts are easy to miss day by day. HearthGuard tracks morning start drift, overnight wake-ups, daytime movement, and near-misses across 7, 28, and 56 days — and compiles a printable clinical-prep brief before appointments.",
    highlights: [
      "Plain-language observations ('Mornings starting ~35 min later over 4 weeks')",
      "One-click Print / Save PDF Doctor's-Visit Summary sheet",
      "CPU pose-derived gait & sit-to-stand mobility metrics coming in Phase 2",
    ],
  },
  {
    badge: "Daily Reassurance",
    badgeClass: "status-ok",
    title: "One Warm Update, At the Hour You Choose",
    body: "Skip scrolling through hours of camera clips. HearthGuard writes a calm, plain-language summary of the day and sends it once at your preferred evening hour, while keeping prior days browsable anytime.",
    highlights: [
      "Live-updating Today summary plus permanent earlier-day archive",
      "Chronological Today's Story timeline of milestones, visits, and check-ins",
      "One-tap 'Away / With Me' mode pauses routine alerts when visiting together",
    ],
  },
  {
    badge: "Caregiver Visibility",
    badgeClass: "status-ok",
    title: "Dignified, Non-Biometric Caregiver Visit Logs",
    body: "Know when scheduled care arrives, how long visits last, and whether a scheduled visit is running late, short, or missed — using strictly anonymous doorway and occupancy counts with zero facial recognition or behavioral scoring.",
    highlights: [
      "Weekly schedule compliance checks with customizable grace windows",
      "Non-biometric arrival, departure, and duration records",
      "Respects caregiver and resident dignity under CCPA/CPRA & BIPA",
    ],
  },
];

export default function FeaturesPage() {
  return (
    <div className="container main-content">
      <div className="page-header" style={{ marginBottom: "2rem" }}>
        <div>
          <span className="page-eyebrow">Everything HearthGuard Does</span>
          <h1>Calm awareness for everyday life. Reliable escalation for real emergencies.</h1>
          <p className="page-subtitle" style={{ maxWidth: "62ch" }}>
            Designed from day one around the cameras already in the home, with zero audio capture
            and zero facial recognition.
          </p>
        </div>
        <div className="inline-actions">
          <Link href="/dashboard" className="btn btn-primary btn-pill">
            Open Family App
          </Link>
          <Link href="/pricing" className="btn btn-secondary btn-pill">
            View Pricing
          </Link>
        </div>
      </div>

      <div className="two-col-layout">
        {FEATURES.map((f) => (
          <article key={f.title} className="card" style={{ display: "flex", flexDirection: "column" }}>
            <span
              className={`status-badge ${f.badgeClass}`}
              style={{ alignSelf: "flex-start", marginBottom: "0.75rem" }}
            >
              {f.badge}
            </span>
            <h2 style={{ margin: "0 0 0.6rem", fontSize: "1.35rem" }}>{f.title}</h2>
            <p className="muted" style={{ margin: "0 0 0.9rem" }}>
              {f.body}
            </p>
            <ul style={{ margin: "auto 0 0", paddingLeft: "1.2rem", color: "var(--text-muted)" }}>
              {f.highlights.map((h) => (
                <li key={h} style={{ marginBottom: "0.35rem", fontSize: "0.92rem" }}>
                  {h}
                </li>
              ))}
            </ul>
          </article>
        ))}
      </div>

      <div className="card-tint" style={{ marginTop: "1rem" }}>
        <div className="card-header-row">
          <div>
            <span className="page-eyebrow">On Our Roadmap</span>
            <h2 style={{ margin: 0 }}>Proactive Pre-Fall &amp; Multi-Vendor Expansion</h2>
          </div>
          <Link href="/providers" className="btn btn-secondary btn-sm btn-pill">
            See Clinical RPM/RTM Plan &rarr;
          </Link>
        </div>
        <div className="three-col-grid">
          <div>
            <strong>Passive Mobility Trends (CPU)</strong>
            <p className="small-dim" style={{ margin: "0.3rem 0 0" }}>
              Ground-plane gait speed proxy, sit-to-stand counts, and leaning/furniture-support
              drift derived from our existing 17-point COCO skeleton pipeline.
            </p>
          </div>
          <div>
            <strong>Opt-In Hazard &amp; Kitchen Checks</strong>
            <p className="small-dim" style={{ margin: "0.3rem 0 0" }}>
              Optional face-blurred scene checks for walkway trip hazards and unattended stoves,
              strictly gated behind explicit opt-in and partner-agreement review.
            </p>
          </div>
          <div>
            <strong>Multi-Vendor &amp; Local Edge</strong>
            <p className="small-dim" style={{ margin: "0.3rem 0 0" }}>
              Works with Ring cameras today and is architected for LAN RTSP/ONVIF cameras and
              zero-touch local edge hardware so families are never locked in.
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}
