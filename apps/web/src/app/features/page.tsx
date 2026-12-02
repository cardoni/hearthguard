import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = {
  title: "Features",
  description:
    "Explore HearthGuard's fall detection, instant blurred replay, night awareness, Ask HearthGuard, daily summaries, caregiver check-ins, and 8-week mobility trends.",
};

const FEATURES = [
  {
    badge: "Urgent Safety",
    badgeClass: "status-danger",
    title: "Fall Detection — Even If They Can't Get Up",
    body: "Motion-clip apps stop looking once a short video ends. HearthGuard keeps checking the room until someone is safely up and moving, knows the difference between napping on the couch and falling on the floor, and notices if they slip out of view.",
    highlights: [
      "Texts and calls your family in order — just press 1 on the phone to confirm you've got it",
      "Instant face-blurred frame replay so you see what happened in seconds",
      "Nothing gets dismissed by accident when previewing a text link, and alerts stay open until a real person confirms",
    ],
  },
  {
    badge: "Night Awareness",
    badgeClass: "status-warn",
    title: "Quiet Overnight Story — With Alerts Only When It Counts",
    body: "An ordinary 2:15 AM trip to the kitchen waits politely for the morning summary. When a night breaks the pattern — repeated restless trips, staying up too long, longer-than-usual bathroom visits, or an unexpected 2 AM front door — HearthGuard reaches you right away.",
    highlights: [
      "Customizable quiet night hours and restlessness sensitivity",
      "Works from hallway or shared-room cameras — no bedroom camera required",
      "Morning Overnight Story sums up every trip and duration in one glance",
    ],
  },
  {
    badge: "Ask HearthGuard",
    badgeClass: "status-brand",
    title: "Ask What Happened in Plain English",
    body: "Ask whether the morning started on time, how last night went, when the caregiver arrived, or whether walking pace changed this week. Answers point to exact moments and stay 100% honest about rooms without cameras.",
    highlights: [
      "Answers privately from today's room timeline without sending video to outside chatbots",
      "Attaches face-blurred snapshots whenever relevant",
      "Covers morning starts, overnight check-ins, caregiver visits, mobility, and safety alerts",
    ],
  },
  {
    badge: "Changes Over Time",
    badgeClass: "status-ok",
    title: "8-Week Routine & Mobility Trends + Doctor's-Visit Summary",
    body: "Gradual shifts are easy to miss day by day. HearthGuard tracks morning start times, overnight wake-ups, walking pace, getting up from chairs, and near-misses across 7, 28, and 56 days — and compiles a printable one-page summary before appointments.",
    highlights: [
      "Plain-language observations ('Mornings starting ~35 min later over 4 weeks')",
      "Passive walking pace, chair-rise, and steadiness trends — no wearable needed",
      "One-click Print / Save PDF Doctor's-Visit Summary sheet",
    ],
  },
  {
    badge: "Daily Reassurance",
    badgeClass: "status-ok",
    title: "One Warm Update, At the Hour You Choose",
    body: "Skip scrolling through hours of camera clips. HearthGuard writes a calm, plain-language summary of the day and sends it once at your preferred evening hour, while keeping earlier days browsable anytime.",
    highlights: [
      "Live-updating Today summary plus browsable earlier-day archive",
      "Chronological Today's Story timeline of milestones, visits, and check-ins",
      "One-tap 'Away / With Me' mode pauses routine alerts when visiting together",
    ],
  },
  {
    badge: "Caregiver Visibility",
    badgeClass: "status-ok",
    title: "Private Caregiver Check-Ins (No Facial Recognition)",
    body: "Know when scheduled care arrives, how long visits last, and whether a scheduled visit is running late, short, or missed — using anonymous room counts with zero facial recognition and zero caregiver scoring.",
    highlights: [
      "Weekly schedule reminders with customizable grace windows",
      "Simple arrival, departure, and visit-length records",
      "Respects caregiver and resident dignity — no face profiles ever created",
    ],
  },
];

export default function FeaturesPage() {
  return (
    <div className="container main-content">
      <div className="page-header" style={{ marginBottom: "2rem" }}>
        <div>
          <span className="page-eyebrow">Everything HearthGuard Does</span>
          <h1>Calm awareness for everyday life. Reliable alerts when it matters most.</h1>
          <p className="page-subtitle" style={{ maxWidth: "62ch" }}>
            Designed from day one around the cameras already in the home, with zero audio capture
            and no facial recognition.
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
            <span className="page-eyebrow">Built for Families &amp; Care Teams</span>
            <h2 style={{ margin: 0 }}>Proactive Mobility, Instant Replay &amp; Open Camera Choice</h2>
          </div>
          <Link href="/providers" className="btn btn-secondary btn-sm btn-pill">
            For Care Agencies &rarr;
          </Link>
        </div>
        <div className="three-col-grid">
          <div>
            <strong>Gentle Mobility Trends</strong>
            <p className="small-dim" style={{ margin: "0.3rem 0 0" }}>
              Notice slower walking pace, extra effort standing from chairs, or leaning on furniture
              for balance — automatically, without wearables.
            </p>
          </div>
          <div>
            <strong>Optional Hazard &amp; Kitchen Checks</strong>
            <p className="small-dim" style={{ margin: "0.3rem 0 0" }}>
              Opt-in face-blurred checks for walkway clutter or kitchen safety cues, off by default
              and always under your family&apos;s control.
            </p>
          </div>
          <div>
            <strong>No Camera Lock-In</strong>
            <p className="small-dim" style={{ margin: "0.3rem 0 0" }}>
              Connect Ring cameras in minutes, or add standard home RTSP cameras and local edge
              bridges directly in the guided Setup Wizard.
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}
