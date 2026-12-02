import Link from "next/link";

export function SiteFooter() {
  return (
    <footer className="site-footer" role="contentinfo">
      <div className="container">
        <div className="footer-grid">
          <div>
            <Link href="/" className="brand" style={{ marginBottom: "0.75rem" }}>
              <img
                src="/icons/icon.svg"
                alt=""
                width={30}
                height={30}
                className="brand-icon"
                aria-hidden="true"
              />
              <span>
                Hearth<span className="brand-guard">Guard</span>
              </span>
            </Link>
            <p className="muted" style={{ maxWidth: "36ch", margin: "0.4rem 0 0" }}>
              Calm, video-only fall &amp; long-lie detection, daily reassurance, and routine trends
              on the cameras already in the home. Built to feel like care, never surveillance.
            </p>
          </div>

          <div>
            <h3 className="footer-col-title">Product</h3>
            <ul className="footer-links">
              <li>
                <Link href="/features">All Features</Link>
              </li>
              <li>
                <Link href="/privacy">How Privacy Works</Link>
              </li>
              <li>
                <Link href="/pricing">Whole-Home Pricing</Link>
              </li>
              <li>
                <Link href="/providers">For RPM &amp; Care Agencies</Link>
              </li>
            </ul>
          </div>

          <div>
            <h3 className="footer-col-title">Family App</h3>
            <ul className="footer-links">
              <li>
                <Link href="/dashboard">Today Overview</Link>
              </li>
              <li>
                <Link href="/ask">Ask HearthGuard</Link>
              </li>
              <li>
                <Link href="/trends">Changes Over Time</Link>
              </li>
              <li>
                <Link href="/incidents">Safety Alerts</Link>
              </li>
              <li>
                <Link href="/care">Care &amp; Alert Rules</Link>
              </li>
            </ul>
          </div>

          <div>
            <h3 className="footer-col-title">Trust &amp; Controls</h3>
            <ul className="footer-links">
              <li>
                <Link href="/legal">Consent &amp; Legal Center</Link>
              </li>
              <li>
                <Link href="/setup/zones">Room Zone Setup</Link>
              </li>
              <li>
                <Link href="/ingestion">System Diagnostics</Link>
              </li>
            </ul>
          </div>
        </div>

        <div className="footer-disclaimer">
          <strong>General-Wellness Notice:</strong> HearthGuard is a reassurance and safety-awareness
          tool, not a medical device, and <strong>never calls 911 automatically</strong>. It does
          not diagnose medical conditions. Everyone living in or caring for the home must be
          informed that video-only monitoring is active. In an emergency, always call 911 directly.
          &nbsp;&bull;&nbsp; Zero audio capture (CA Penal Code &sect;632) &bull; Zero facial
          recognition or biometrics (CCPA/CPRA/BIPA) &bull; Faces blurred before storage.
        </div>
      </div>
    </footer>
  );
}
