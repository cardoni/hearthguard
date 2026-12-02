import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = {
  title: "How Privacy Works",
  description:
    "Video-only (zero audio), zero facial recognition, faces blurred before storage, 30-day incident-only TTL, and full media access audit logs.",
};

export default function PrivacyShowcasePage() {
  return (
    <div className="container main-content">
      <div className="page-header" style={{ marginBottom: "2rem" }}>
        <div>
          <span className="page-eyebrow">Dignity &amp; Privacy First</span>
          <h1>Keep the home feeling like home.</h1>
          <p className="page-subtitle" style={{ maxWidth: "60ch" }}>
            Privacy isn&apos;t a toggle buried in settings. HearthGuard enforces video-only capture,
            automatic face blurring, and zero facial recognition from the ground up.
          </p>
        </div>
        <Link href="/legal" className="btn btn-primary btn-pill">
          Open Household Consent Center
        </Link>
      </div>

      <div className="hero-visual-frame" style={{ marginBottom: "2rem", maxHeight: "420px" }}>
        <img
          src="/images/privacy-living-room.jpg"
          alt="Dignified view of a sunlit living room demonstrating non-invasive home monitoring"
          style={{ maxHeight: "420px", objectFit: "cover" }}
        />
        <div className="hero-float-card">
          <div>
            <strong>Alert photos are never saved unblurred</strong>
            <div style={{ fontSize: "0.85rem", color: "#57534e" }}>
              No audio &bull; Faces blurred automatically &bull; Movement only, never identity
            </div>
          </div>
          <span className="status-badge status-ok">No Facial Recognition</span>
        </div>
      </div>

      <div className="two-col-layout">
        <div className="card">
          <span className="status-badge status-ok" style={{ marginBottom: "0.65rem" }}>
            CA Penal Code &sect;632 Compliant
          </span>
          <h2 style={{ margin: "0 0 0.5rem" }}>Strictly Video-Only (No Audio, Ever)</h2>
          <p className="muted" style={{ margin: 0 }}>
            HearthGuard never asks for microphone access and blocks audio streams before video even
            reaches our servers. Private conversations at home stay completely private.
          </p>
        </div>

        <div className="card">
          <span className="status-badge status-ok" style={{ marginBottom: "0.65rem" }}>
            CCPA / CPRA / BIPA Safe
          </span>
          <h2 style={{ margin: "0 0 0.5rem" }}>No Facial Recognition or Identity Profiles</h2>
          <p className="muted" style={{ margin: 0 }}>
            Unlike elder-care apps that enroll faces, HearthGuard never creates, stores, or matches
            faceprints or voiceprints. Caregiver check-ins rely only on anonymous room counts.
          </p>
        </div>

        <div className="card">
          <span className="status-badge status-brand" style={{ marginBottom: "0.65rem" }}>
            Blurred Before Saving
          </span>
          <h2 style={{ margin: "0 0 0.5rem" }}>Faces Blurred First &amp; Automatic Deletion</h2>
          <p className="muted" style={{ margin: 0 }}>
            When an urgent safety alert captures a short replay so your family can see what
            happened, faces are blurred in memory before anything is saved. Alert frames expire
            automatically after 30 days (or as short as 7 days).
          </p>
        </div>

        <div className="card">
          <span className="status-badge status-brand" style={{ marginBottom: "0.65rem" }}>
            Full Accountability
          </span>
          <h2 style={{ margin: "0 0 0.5rem" }}>Consent Record &amp; View History</h2>
          <p className="muted" style={{ margin: 0 }}>
            Every household records informed consent and caregiver notices in a permanent log. Every
            single time someone opens a blurred alert replay, HearthGuard records who viewed it and
            when.
          </p>
        </div>
      </div>

      <div className="banner banner-warn" role="note" style={{ marginTop: "0.5rem" }}>
        <strong>Consent &amp; Placement:</strong> The person living in the home must always know
        HearthGuard is active. We recommend placing cameras only in shared spaces (living room,
        kitchen, hallway) and keeping private bathrooms and bedrooms camera-free.
      </div>
    </div>
  );
}
