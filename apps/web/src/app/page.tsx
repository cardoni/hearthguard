import Link from "next/link";
import {
  AskDemoShowcase,
  MotionVsStoryComparison,
  WholeHomeSavingsCalculator,
} from "@/components/LandingInteractive";

export default function HomePage() {
  return (
    <div className="main-content-marketing">
      {/* Hero */}
      <section className="hero-section" aria-labelledby="hero-heading">
        <div className="container">
          <div className="hero-grid">
            <div>
              <span className="page-eyebrow">Video-Only Senior Safety &amp; Reassurance</span>
              <h1 id="hero-heading" className="hero-title">
                Know your parent is safe &mdash; without turning home into surveillance.
              </h1>
              <p className="hero-lead">
                HearthGuard turns the Ring cameras already in the home into a calm early-warning
                system. It catches falls and motionless long lies, summarizes each day in plain
                language, and answers family questions &mdash; with zero audio, zero facial
                recognition, and flat whole-home pricing.
              </p>

              <div className="inline-actions" style={{ marginBottom: "1.5rem" }}>
                <Link id="cta-open-dashboard" href="/dashboard" className="btn btn-primary btn-lg btn-pill">
                  Open Family App &rarr;
                </Link>
                <Link id="cta-see-pricing" href="/pricing" className="btn btn-secondary btn-lg btn-pill">
                  Whole-Home Pricing ($14.99/mo)
                </Link>
              </div>

              <div className="inline-actions">
                <span className="status-badge status-ok">No wearable required</span>
                <span className="status-badge">Zero audio (CA &sect;632)</span>
                <span className="status-badge">Zero facial recognition</span>
                <span className="status-badge">Works with Ring</span>
              </div>
            </div>

            <div className="hero-visual-frame">
              <img
                src="/images/hero-living-room.jpg"
                alt="Sunlit living room with cozy armchair and discreet indoor camera on wall shelf"
              />
              <div className="hero-float-card">
                <div>
                  <strong style={{ display: "block", fontSize: "0.95rem" }}>
                    Morning looks normal
                  </strong>
                  <span style={{ fontSize: "0.84rem", color: "#57534e" }}>
                    Up around 7:42 AM &bull; Living Room active &bull; 0 urgent alerts
                  </span>
                </div>
                <span className="status-badge status-ok">All looks well</span>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* The Little Things Before The Big Things */}
      <section className="marketing-section marketing-section-tinted" aria-labelledby="moments-heading">
        <div className="container">
          <span className="page-eyebrow">Beyond Simple Motion Alerts</span>
          <h2 id="moments-heading" className="section-heading">
            Catch the long lie, the restless night, and the morning that looks different.
          </h2>
          <p className="section-lead">
            Unlike clip-only apps that stop watching after a 30-second motion video, HearthGuard
            actively checks the room until someone is safely up and moving &mdash; while keeping
            ordinary days completely quiet.
          </p>

          <div className="three-col-grid">
            <article className="editorial-card">
              <img
                src="/images/privacy-living-room.jpg"
                alt="Sunlit living room where an older adult walks calmly toward the window"
                className="editorial-card-img"
              />
              <div className="editorial-card-body">
                <span className="status-badge status-danger" style={{ alignSelf: "flex-start" }}>
                  Fall &amp; Long-Lie Safety
                </span>
                <h3 style={{ margin: "0.35rem 0 0" }}>A fall detected. Your family ladder rings.</h3>
                <p className="muted" style={{ margin: 0 }}>
                  Two-tier floor detection plus blind-spot disappearance escalates sequentially via
                  push, SMS, and voice call with keypad confirmation until a person responds.
                </p>
              </div>
            </article>

            <article className="editorial-card">
              <img
                src="/images/night-hallway.jpg"
                alt="Softly lit home hallway at night with warm amber nightlight"
                className="editorial-card-img"
              />
              <div className="editorial-card-body">
                <span className="status-badge status-warn" style={{ alignSelf: "flex-start" }}>
                  Night Awareness
                </span>
                <h3 style={{ margin: "0.35rem 0 0" }}>
                  Sleep through ordinary nights. Hear about unusual ones.
                </h3>
                <p className="muted" style={{ margin: 0 }}>
                  A single 2:15 AM hallway trip waits politely for morning. Four restless trips,
                  extended time out of bed, or a 2 AM front door alerts you right away.
                </p>
              </div>
            </article>

            <article className="editorial-card">
              <img
                src="/images/morning-kitchen.jpg"
                alt="Warm sunlit home kitchen counter with morning kettle and mug"
                className="editorial-card-img"
              />
              <div className="editorial-card-body">
                <span className="status-badge status-ok" style={{ alignSelf: "flex-start" }}>
                  Daily Reassurance &amp; Trends
                </span>
                <h3 style={{ margin: "0.35rem 0 0" }}>
                  Notice the slow shifts weeks before a crisis.
                </h3>
                <p className="muted" style={{ margin: 0 }}>
                  One warm evening summary at the hour you choose, plus 8-week routine trends and a
                  printable Doctor&apos;s-Visit Summary for appointments.
                </p>
              </div>
            </article>
          </div>
        </div>
      </section>

      {/* Motion Noise vs. Contextual Clarity */}
      <section className="marketing-section" aria-labelledby="noise-heading">
        <div className="container">
          <span className="page-eyebrow">Alerts That Matter</span>
          <h2 id="noise-heading" className="section-heading">
            A motion alert won&apos;t tell you what went wrong.
          </h2>
          <p className="section-lead">
            When every ring of your phone looks the same, real moments get buried. HearthGuard
            stays silent for everyday living and speaks up clearly when something actually needs
            your attention.
          </p>
          <MotionVsStoryComparison />
        </div>
      </section>

      {/* Ask HearthGuard Interactive Showcase */}
      <section className="marketing-section marketing-section-tinted" aria-labelledby="ask-heading">
        <div className="container">
          <div className="two-col-layout" style={{ alignItems: "center" }}>
            <div>
              <span className="page-eyebrow">Ask HearthGuard</span>
              <h2 id="ask-heading" className="section-heading">
                Answers in seconds, without scrolling hours of footage.
              </h2>
              <p className="section-lead" style={{ marginBottom: "1.25rem" }}>
                Ask about last night, morning activity, caregiver arrivals, or safety events in
                plain English. HearthGuard answers from private structured room signals and tells
                you honestly when a room isn&apos;t covered.
              </p>
              <div className="inline-actions">
                <Link href="/ask" className="btn btn-primary btn-pill">
                  Try Ask HearthGuard
                </Link>
                <Link href="/features" className="btn btn-secondary btn-pill">
                  Explore All Features
                </Link>
              </div>
            </div>
            <AskDemoShowcase />
          </div>
        </div>
      </section>

      {/* Privacy Guarantee Strip */}
      <section className="marketing-section" aria-labelledby="privacy-heading">
        <div className="container">
          <span className="page-eyebrow">Privacy by Architecture</span>
          <h2 id="privacy-heading" className="section-heading">
            Built to feel like care, never a surveillance system.
          </h2>
          <p className="section-lead">
            Most competitors offer facial recognition or record continuous audio clips. HearthGuard
            enforces privacy in code before a single frame is stored.
          </p>

          <div className="pipeline-flow">
            <div className="pipeline-step">
              <div className="pipeline-step-num">01 &bull; Video-Only</div>
              <div className="pipeline-step-title">Zero audio, ever</div>
              <p className="small-dim" style={{ margin: 0 }}>
                Audio streams are rejected at the media demuxer and WebRTC SDP layer (CA Penal Code
                &sect;632 compliant).
              </p>
            </div>
            <div className="pipeline-step">
              <div className="pipeline-step-num">02 &bull; Blurred First</div>
              <div className="pipeline-step-title">Faces blurred in memory</div>
              <p className="small-dim" style={{ margin: 0 }}>
                Detected faces are blurred before any alert snapshot is saved, with automatic
                30-day expiration.
              </p>
            </div>
            <div className="pipeline-step">
              <div className="pipeline-step-num">03 &bull; Zero Biometrics</div>
              <div className="pipeline-step-title">No facial recognition</div>
              <p className="small-dim" style={{ margin: 0 }}>
                Anonymous 17-point body posture and non-biometric doorway counts only — never face
                templates or caregiver scoring.
              </p>
            </div>
            <div className="pipeline-step">
              <div className="pipeline-step-num">04 &bull; Family Control</div>
              <div className="pipeline-step-title">Audit log &amp; Away mode</div>
              <p className="small-dim" style={{ margin: 0 }}>
                Every alert view is logged, consent is recorded transparently, and one tap pauses
                monitoring when you visit.
              </p>
            </div>
          </div>

          <div className="inline-actions">
            <Link href="/privacy" className="btn btn-secondary btn-pill">
              Read How Privacy Works &rarr;
            </Link>
          </div>
        </div>
      </section>

      {/* Whole-Home Pricing Preview */}
      <section className="marketing-section marketing-section-tinted" aria-labelledby="pricing-preview">
        <div className="container">
          <div style={{ marginBottom: "1.5rem" }}>
            <span className="page-eyebrow">Fair Whole-Home Pricing</span>
            <h2 id="pricing-preview" className="section-heading">
              Cover the whole home without paying per camera.
            </h2>
            <p className="section-lead" style={{ marginBottom: 0 }}>
              Because HearthGuard runs efficient pose analysis instead of taxing you per video
              stream, one flat subscription protects up to 8 cameras across the home.
            </p>
          </div>
          <WholeHomeSavingsCalculator />
          <div className="inline-actions" style={{ marginTop: "1.25rem" }}>
            <Link href="/pricing" className="btn btn-primary btn-lg btn-pill">
              See Full Pricing &amp; Setup Guide &rarr;
            </Link>
            <Link href="/providers" className="btn btn-secondary btn-lg btn-pill">
              Home-Care Agency or RPM Provider?
            </Link>
          </div>
        </div>
      </section>
    </div>
  );
}
