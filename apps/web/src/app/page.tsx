export default function HomePage() {
  return (
    <section aria-labelledby="home-heading">
      <div className="card">
        <h1 id="home-heading">Senior Safety Monitoring &amp; Incident Response</h1>
        <p className="muted">
          HearthGuard detects falls and motionless long lies using video-only computer vision,
          escalates until a human acknowledges, and protects privacy by blurring faces before
          storing incident frames.
        </p>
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
            <strong>Human-in-the-loop:</strong> One-tap options to call the resident, call 911,
            acknowledge, or label a false alarm to continuously improve detection accuracy.
          </li>
        </ul>
      </div>
      <div className="card">
        <h2>Responding to an Alert?</h2>
        <p className="muted">
          Tap the signed alert link sent via SMS or Push notification to open the live incident
          review screen (`/ack/&lt;token&gt;`).
        </p>
      </div>
    </section>
  );
}
