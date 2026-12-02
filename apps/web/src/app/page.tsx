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
              <span className="page-eyebrow">Video-Only Senior Safety &amp; Family Reassurance</span>
              <h1 id="hero-heading" className="hero-title">
                Know your parent is safe &mdash; without turning home into surveillance.
              </h1>
              <p className="hero-lead">
                HearthGuard turns the cameras already in the home into a quiet safety net. It alerts
                your family if a parent falls and can&apos;t get up, lets you replay what happened
                with faces blurred, and sums up each day in plain English &mdash; with zero audio,
                no facial recognition, and one flat whole-home price.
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
                <span className="status-badge status-ok">No pendant to remember</span>
                <span className="status-badge">Zero audio, ever</span>
                <span className="status-badge">No facial recognition</span>
                <span className="status-badge">Works with Ring &amp; more</span>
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
            Know when a fall happens, when a night gets restless, or when a morning feels off.
          </h2>
          <p className="section-lead">
            Unlike clip-only apps that stop watching after a 30-second video, HearthGuard keeps
            checking the room until your parent is safely up and moving &mdash; while keeping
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
                  Fall &amp; Floor Safety
                </span>
                <h3 style={{ margin: "0.35rem 0 0" }}>
                  If a fall happens, your family is reached until someone answers.
                </h3>
                <p className="muted" style={{ margin: 0 }}>
                  Knows the difference between napping on the couch and falling on the floor. Sends
                  a face-blurred replay by text, then calls your family in order until someone
                  presses 1 to confirm they&apos;ve got it.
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
                  A single 2:15 AM trip to the kitchen waits politely for morning. Multiple restless
                  trips, staying up too long, or a 2 AM front door alerts you right away.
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
                  Notice gentle shifts weeks before they become emergencies.
                </h3>
                <p className="muted" style={{ margin: 0 }}>
                  One warm evening summary at the hour you choose, plus 8-week routine and walking
                  pace trends and a printable Doctor&apos;s-Visit Summary for appointments.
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
            When every ping on your phone looks the same, real moments get buried. HearthGuard stays
            silent for everyday living and speaks up clearly when something actually needs your
            attention.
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
                Ask about last night, morning routines, caregiver arrivals, or recent changes in
                plain English. HearthGuard answers privately from today&apos;s room timeline and
                always tells you honestly when a room isn&apos;t covered.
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
          <span className="page-eyebrow">Privacy by Design</span>
          <h2 id="privacy-heading" className="section-heading">
            Built to feel like care, never a surveillance system.
          </h2>
          <p className="section-lead">
            Other apps offer facial recognition or capture room audio. HearthGuard builds privacy
            straight into the foundation before a single frame is ever saved.
          </p>

          <div className="pipeline-flow">
            <div className="pipeline-step">
              <div className="pipeline-step-num">01 &bull; Video-Only</div>
              <div className="pipeline-step-title">No audio, ever</div>
              <p className="small-dim" style={{ margin: 0 }}>
                Microphones are blocked before video even reaches HearthGuard, so private
                conversations stay completely private.
              </p>
            </div>
            <div className="pipeline-step">
              <div className="pipeline-step-num">02 &bull; Blurred First</div>
              <div className="pipeline-step-title">Faces blurred automatically</div>
              <p className="small-dim" style={{ margin: 0 }}>
                Alert replays blur faces in memory before anything is saved, and old alert frames
                automatically delete after 30 days.
              </p>
            </div>
            <div className="pipeline-step">
              <div className="pipeline-step-num">03 &bull; Zero Identity Tracking</div>
              <div className="pipeline-step-title">No facial recognition</div>
              <p className="small-dim" style={{ margin: 0 }}>
                Understands movement, never identity &mdash; zero face profiles, zero voiceprints,
                and zero caregiver scoring.
              </p>
            </div>
            <div className="pipeline-step">
              <div className="pipeline-step-num">04 &bull; Family Control</div>
              <div className="pipeline-step-title">View log &amp; Away mode</div>
              <p className="small-dim" style={{ margin: 0 }}>
                Every alert view is logged, consent is transparent, and one tap pauses alerts when
                you&apos;re visiting together.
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
              One flat subscription protects up to 8 cameras across the living room, kitchen, and
              hallway &mdash; for less than other services charge for a single camera.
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
