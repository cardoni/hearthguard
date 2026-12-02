import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = {
  title: "For Providers & Care Agencies",
  description:
    "Passive home routine, fall safety, and privacy-safe mobility insights delivered via API for RPM/RTM platforms and home-care agencies.",
};

const SAMPLE_JSON = `{
  "home_id": "home_0142",
  "period": "2026-11-30",
  "privacy_mode": "video_only_zero_biometrics",
  "metrics": {
    "first_morning_activity_local": "07:48",
    "overnight_trips": 1,
    "active_rooms": ["Living Room", "Kitchen", "Hallway"],
    "caregiver_visits_completed": 1,
    "near_miss_events": 0,
    "fall_incidents": 0
  },
  "mobility_summary": {
    "avg_walking_speed_mps": 0.84,
    "sit_to_stand_count": 11
  }
}`;

export default function ProvidersPage() {
  return (
    <div className="container main-content">
      <div className="page-header" style={{ marginBottom: "2rem" }}>
        <div>
          <span className="page-eyebrow">HearthGuard for RPM, RTM &amp; Home-Care Agencies</span>
          <h1>Passive home safety &amp; mobility insights, delivered by API.</h1>
          <p className="page-subtitle" style={{ maxWidth: "64ch" }}>
            Support aging-in-place programs with structured daily routines, overnight restlessness,
            privacy-safe caregiver visit verification, and fall safety &mdash; without requiring
            older adults to charge or wear a pendant.
          </p>
        </div>
        <div className="inline-actions">
          <Link href="/agency" className="btn btn-primary btn-pill">
            Open Fleet Portal
          </Link>
          <Link href="/pricing" className="btn btn-secondary btn-pill">
            Compare Plans
          </Link>
        </div>
      </div>

      <div className="three-col-grid" style={{ marginBottom: "1.75rem" }}>
        <div className="card">
          <span className="page-eyebrow">01 &bull; Safety &amp; Falls</span>
          <h2 style={{ marginTop: 0 }}>Fall &amp; Unassisted Floor Safety</h2>
          <p className="muted" style={{ marginBottom: 0 }}>
            Continuous room checks catch sudden falls, extended time on the floor, and near-misses
            &mdash; paired with instant face-blurred frame replay for fast triage.
          </p>
        </div>
        <div className="card">
          <span className="page-eyebrow">02 &bull; Routine &amp; Mobility</span>
          <h2 style={{ marginTop: 0 }}>Multi-Week Mobility &amp; Trend Rollups</h2>
          <p className="muted" style={{ marginBottom: 0 }}>
            Track walking pace (m/s), chair-rise counts, morning start drift, overnight wake-ups,
            and printable 8-week Doctor&apos;s-Visit Summaries inside your care workflow.
          </p>
        </div>
        <div className="card">
          <span className="page-eyebrow">03 &bull; Care Operations</span>
          <h2 style={{ marginTop: 0 }}>BIPA-Safe Visit Verification</h2>
          <p className="muted" style={{ marginBottom: 0 }}>
            Verify scheduled aide arrival, departure, and duration via anonymous room and doorway
            counts &mdash; zero facial recognition, zero audio recording.
          </p>
        </div>
      </div>

      <div className="two-col-layout">
        <div className="card">
          <span className="page-eyebrow">Open Camera Platform</span>
          <h2 style={{ marginTop: 0 }}>Your camera ecosystem. One clean JSON API.</h2>
          <p className="muted">
            HearthGuard works across the cameras already installed in client homes &mdash; Ring
            cameras, standard LAN RTSP/ONVIF cameras, or local edge bridges &mdash; delivering one
            consistent data stream to your care platform.
          </p>
          <ul className="clean-list" style={{ fontSize: "0.94rem" }}>
            <li>
              <strong>Multi-home isolation:</strong> Scoped organization and home tokens with full
              audit logging
            </li>
            <li>
              <strong>Predictable unit economics:</strong> Lightweight CPU vision built to scale
              profitably across thousands of residences
            </li>
            <li>
              <strong>Passive Mobility API:</strong> Walking speed (m/s), cadence, sit-to-stand
              counts, and balance-support cues via <code>GET /v1/rpm/homes/&#123;id&#125;/mobility</code>
            </li>
          </ul>
        </div>

        <div className="card">
          <span className="page-eyebrow">API Response Preview</span>
          <h2 style={{ marginTop: 0 }}>Example Daily Wellness Payload</h2>
          <pre
            style={{
              background: "var(--code-bg)",
              border: "1px solid var(--border)",
              borderRadius: 12,
              padding: "1rem",
              overflowX: "auto",
              fontSize: "0.84rem",
              lineHeight: 1.55,
              margin: 0,
            }}
          >
            {SAMPLE_JSON}
          </pre>
        </div>
      </div>
    </div>
  );
}
