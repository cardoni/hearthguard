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
            Privacy isn&apos;t a toggle hidden in settings. HearthGuard enforces video-only capture,
            in-memory face blurring, and zero biometrics at the architectural level.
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
            <strong>Raw frames are never stored unblurred</strong>
            <div style={{ fontSize: "0.85rem", color: "#57534e" }}>
              Audio rejected &bull; Faces blurred in memory &bull; Anonymous 17-point body pose only
            </div>
          </div>
          <span className="status-badge status-ok">Zero Biometrics</span>
        </div>
      </div>

      <div className="two-col-layout">
        <div className="card">
          <span className="status-badge status-ok" style={{ marginBottom: "0.65rem" }}>
            CA Penal Code &sect;632
          </span>
          <h2 style={{ margin: "0 0 0.5rem" }}>Strictly Video-Only (Zero Audio)</h2>
          <p className="muted" style={{ margin: 0 }}>
            HearthGuard never requests microphone permissions, rejects audio tracks at the media
            demuxer (<code>allowed_media_types=&quot;video&quot;</code>), and rejects any WebRTC
            SDP containing <code>m=audio</code>. Private conversations stay completely private.
          </p>
        </div>

        <div className="card">
          <span className="status-badge status-ok" style={{ marginBottom: "0.65rem" }}>
            CCPA / CPRA / BIPA Safe
          </span>
          <h2 style={{ margin: "0 0 0.5rem" }}>Zero Facial Recognition or Biometrics</h2>
          <p className="muted" style={{ margin: 0 }}>
            Unlike elder-care apps that offer facial-recognition enrollment, HearthGuard never
            creates, stores, or matches faceprints or voiceprints. Caregiver visit logs use purely
            anonymous doorway &amp; occupancy counts.
          </p>
        </div>

        <div className="card">
          <span className="status-badge status-brand" style={{ marginBottom: "0.65rem" }}>
            In-Memory Redaction
          </span>
          <h2 style={{ margin: "0 0 0.5rem" }}>Faces Blurred First &amp; Short Retention</h2>
          <p className="muted" style={{ margin: 0 }}>
            When an urgent safety alert captures snapshots so family can verify what happened,
            detected heads are blurred in memory before anything is written to disk. Stored incident
            frames auto-expire after 30 days (configurable down to 7 days).
          </p>
        </div>

        <div className="card">
          <span className="status-badge status-brand" style={{ marginBottom: "0.65rem" }}>
            Full Accountability
          </span>
          <h2 style={{ margin: "0 0 0.5rem" }}>Consent Ledger &amp; Media Audit Trail</h2>
          <p className="muted" style={{ margin: 0 }}>
            Every household records informed resident consent and visiting caregiver notices in an
            immutable ledger. Every single view of a face-blurred alert frame records who opened it,
            when, and via which channel.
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
