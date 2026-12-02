import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = {
  title: "For Providers & Care Agencies",
  description:
    "Passive home routine, safety, and non-biometric mobility telemetry delivered via API for RPM/RTM platforms and home-care agencies.",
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
  "phase2_pose_mobility_preview": {
    "gait_speed_proxy_m_s": 0.84,
    "sit_to_stand_count": 11
  }
}`;

export default function ProvidersPage() {
  return (
    <div className="container main-content">
      <div className="page-header" style={{ marginBottom: "2rem" }}>
        <div>
          <span className="page-eyebrow">HearthGuard for RPM, RTM &amp; Home-Care Agencies</span>
          <h1>Passive home safety &amp; routine intelligence, delivered by API.</h1>
          <p className="page-subtitle" style={{ maxWidth: "64ch" }}>
            Support aging-in-place programs with structured daily activity, overnight restlessness,
            non-biometric caregiver visit verification, and fall safety &mdash; without requiring
            patients to charge or wear a pendant.
          </p>
        </div>
        <div className="inline-actions">
          <Link href="/dashboard" className="btn btn-primary btn-pill">
            Preview Live App
          </Link>
          <Link href="/pricing" className="btn btn-secondary btn-pill">
            Compare Plans
          </Link>
        </div>
      </div>

      <div className="three-col-grid" style={{ marginBottom: "1.75rem" }}>
        <div className="card">
          <span className="page-eyebrow">01 &bull; Safety &amp; Falls</span>
          <h2 style={{ marginTop: 0 }}>Long-Lie &amp; Near-Miss Capture</h2>
          <p className="muted" style={{ marginBottom: 0 }}>
            Two-tier floor persistence, blind-spot disappearance tracking, and near-miss logging
            built on permissive Apache-2.0 COCO pose models (zero AGPL licensing risk).
          </p>
        </div>
        <div className="card">
          <span className="page-eyebrow">02 &bull; Routine &amp; Night</span>
          <h2 style={{ marginTop: 0 }}>Multi-Week Trend Rollups</h2>
          <p className="muted" style={{ marginBottom: 0 }}>
            Track morning start drift, overnight wake-up counts, daytime movement changes, and
            8-week Doctor&apos;s-Visit Summaries directly inside your care coordination workflow.
          </p>
        </div>
        <div className="card">
          <span className="page-eyebrow">03 &bull; Care Operations</span>
          <h2 style={{ marginTop: 0 }}>BIPA-Safe Visit Verification</h2>
          <p className="muted" style={{ marginBottom: 0 }}>
            Verify scheduled aide arrival, departure, and duration via strictly anonymous doorway
            &amp; occupancy counts &mdash; zero facial recognition, zero audio recording.
          </p>
        </div>
      </div>

      <div className="two-col-layout">
        <div className="card">
          <span className="page-eyebrow">ADR-005 Vendor-Agnostic Architecture</span>
          <h2 style={{ marginTop: 0 }}>Your camera ecosystem. Our clean JSON boundary.</h2>
          <p className="muted">
            HearthGuard decouples camera ingestion from vision inference and telemetry delivery.
            Deploy on Ring cameras already in patient homes, LAN RTSP/ONVIF cameras, or future
            pre-provisioned local edge appliances.
          </p>
          <ul className="clean-list" style={{ fontSize: "0.94rem" }}>
            <li>
              <strong>Multi-tenant org isolation:</strong> Scoped tokens per organization and home
            </li>
            <li>
              <strong>Sub-$3/home/month COGS profile:</strong> CPU ONNX inference without GPU lock-in
            </li>
            <li>
              <strong>Phase 2 Pose Mobility API:</strong> Ground-plane walking speed proxy,
              sit-to-stand counts, and stability drift computed from 17-point COCO skeletons
            </li>
          </ul>
        </div>

        <div className="card">
          <span className="page-eyebrow">Structured Telemetry Preview</span>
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
