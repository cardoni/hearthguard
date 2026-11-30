import Link from "next/link";

export default function HomePage() {
  return (
    <section aria-labelledby="home-heading">
      <div className="card">
        <h1 id="home-heading" style={{ marginTop: 0 }}>
          Video-Only Senior Safety Monitoring &amp; Family Response
        </h1>
        <p className="muted">
          HearthGuard monitors shared Ring cameras for falls, motionless long lies, missing daily
          activity, and non-biometric caregiver visits &mdash; escalating to designated family
          contacts until acknowledged while blurring faces before any frame is stored.
        </p>
        <div className="actions-grid three-col">
          <Link id="cta-open-dashboard" href="/dashboard" className="btn btn-primary">
            Open Family Dashboard
          </Link>
          <Link id="cta-open-ingestion" href="/ingestion" className="btn btn-accent">
            Live Video Ingestion
          </Link>
          <Link id="cta-open-zones" href="/setup/zones" className="btn btn-secondary">
            Configure Camera Zones
          </Link>
        </div>
      </div>

      <div className="pipeline-flow" aria-label="How HearthGuard processes incoming video">
        <div className="pipeline-step">
          <div className="pipeline-step-num">Stage 1 &bull; Ingest</div>
          <div className="pipeline-step-title">Ring Webhook &amp; Poller</div>
          <p className="small-dim" style={{ margin: 0 }}>
            HMAC-verified Ring human-motion webhooks (plus history-poller fallback) dedupe and
            enqueue durable jobs in Postgres.
          </p>
        </div>
        <div className="pipeline-step">
          <div className="pipeline-step-num">Stage 2 &bull; Video-Only</div>
          <div className="pipeline-step-title">RTSPS &amp; Smart Snapshots</div>
          <p className="small-dim" style={{ margin: 0 }}>
            PyAV opens video-only streams (<code>allowed_media_types=&quot;video&quot;</code>, zero
            audio) with power-aware snapshot probes.
          </p>
        </div>
        <div className="pipeline-step">
          <div className="pipeline-step-num">Stage 3 &bull; Pose CV</div>
          <div className="pipeline-step-title">RTMDet-tiny + RTMPose-s</div>
          <p className="small-dim" style={{ margin: 0 }}>
            CPU ONNX 17-keypoint skeleton tracking, ground-plane ankle zone checks, and two-tier
            fall/long-lie state machines.
          </p>
        </div>
        <div className="pipeline-step">
          <div className="pipeline-step-num">Stage 4 &bull; Response</div>
          <div className="pipeline-step-title">Escalation &amp; Ack</div>
          <p className="small-dim" style={{ margin: 0 }}>
            Face-blurred alerts escalate across push, SMS, and voice DTMF until a human explicitly
            acknowledges.
          </p>
        </div>
      </div>

      <div className="card">
        <h2 style={{ marginTop: 0 }}>Privacy &amp; Safety Guarantees</h2>
        <ul style={{ marginBottom: 0 }}>
          <li>
            <strong>Zero audio capture (CA Penal Code &sect; 632):</strong> Strictly video-only
            across RTSPS demuxing, WHEP SDP offers, and snapshots.
          </li>
          <li>
            <strong>POST-only alert links:</strong> Opening an SMS alert link previews the
            face-blurred frame without auto-acknowledging the alert.
          </li>
          <li>
            <strong>Non-biometric caregiver logs:</strong> Arrival, departure, and duration only
            &mdash; zero facial recognition or behavioral scoring.
          </li>
        </ul>
      </div>
    </section>
  );
}
