import Link from "next/link";

export default function HomePage() {
  return (
    <section aria-labelledby="home-heading">
      <div className="card">
        <h1 id="home-heading">Senior Safety Monitoring &amp; Incident Response</h1>
        <p className="muted">
          HearthGuard detects falls and motionless long lies using video-only computer vision,
          tracks missing expected activity and non-biometric caregiver visits, escalates until a
          human acknowledges, and protects privacy by blurring faces before storing incident frames.
        </p>
        <div className="actions-grid two-col">
          <Link href="/dashboard" className="btn btn-primary">
            Open Family Dashboard
          </Link>
          <Link href="/setup/zones" className="btn btn-secondary">
            Configure Camera Zones
          </Link>
        </div>
      </div>
      <div className="card">
        <h2>Privacy &amp; Safety Guarantees</h2>
        <ul>
          <li>
            <strong>Zero audio capture:</strong> Strictly video-only across RTSPS, WHEP, and
            snapshots.
          </li>
          <li>
            <strong>POST-only alert links:</strong> Opening an SMS alert link previews the
            face-blurred frame without auto-acknowledging the alert.
          </li>
          <li>
            <strong>Non-biometric caregiver logs:</strong> Arrival, departure, and duration only —
            zero facial recognition or behavioral scoring.
          </li>
        </ul>
      </div>
    </section>
  );
}
