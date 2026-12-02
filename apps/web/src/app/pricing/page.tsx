import type { Metadata } from "next";
import Link from "next/link";
import { WholeHomeSavingsCalculator } from "@/components/LandingInteractive";

export const metadata: Metadata = {
  title: "Pricing",
  description:
    "Flat whole-home senior safety monitoring for $14.99/mo up to 8 cameras — no per-camera tax. 14-day free trial.",
};

export default function PricingPage() {
  return (
    <div className="container main-content">
      <div className="page-header" style={{ marginBottom: "2rem" }}>
        <div>
          <span className="page-eyebrow">Simple, Honest Pricing</span>
          <h1>Protect the whole home for one flat monthly price.</h1>
          <p className="page-subtitle" style={{ maxWidth: "60ch" }}>
            Other Ring elder-care apps charge $19/month for every single camera. HearthGuard covers
            up to 8 cameras across the home for less than the cost of one.
          </p>
        </div>
      </div>

      <div className="three-col-grid" style={{ marginBottom: "2.25rem" }}>
        <div className="pricing-card pricing-card-featured">
          <div>
            <span className="status-badge status-brand" style={{ marginBottom: "0.85rem" }}>
              Most Popular &bull; 14-Day Free Trial
            </span>
            <h2 style={{ margin: "0 0 0.4rem" }}>Whole Home</h2>
            <p className="muted" style={{ marginTop: 0 }}>
              Complete safety &amp; reassurance for families using Ring cameras.
            </p>
            <div style={{ margin: "1.25rem 0" }}>
              <span className="price-figure">$14.99</span>
              <span className="muted"> / month per home</span>
            </div>
            <ul className="clean-list" style={{ fontSize: "0.93rem" }}>
              <li>Up to <strong>8 cameras</strong> included (zero per-camera fee)</li>
              <li>Live fall &amp; motionless long-lie detection</li>
              <li>Unlimited family contacts &amp; SMS/voice escalation ladder</li>
              <li>Ask HearthGuard, Overnight Story &amp; Daily Summary</li>
              <li>8-Week Routine Trends &amp; printable Doctor&apos;s-Visit Summary</li>
              <li>Non-biometric caregiver visit logs &amp; schedules</li>
            </ul>
          </div>
          <div style={{ marginTop: "1.5rem" }}>
            <Link href="/dashboard" className="btn btn-primary btn-pill" style={{ width: "100%" }}>
              Start 14-Day Free Trial
            </Link>
          </div>
        </div>

        <div className="pricing-card">
          <div>
            <span className="status-badge" style={{ marginBottom: "0.85rem" }}>
              Annual Savings (2 Months Free)
            </span>
            <h2 style={{ margin: "0 0 0.4rem" }}>Whole Home Annual</h2>
            <p className="muted" style={{ marginTop: 0 }}>
              Every Whole Home capability with predictable yearly billing.
            </p>
            <div style={{ margin: "1.25rem 0" }}>
              <span className="price-figure">$149</span>
              <span className="muted"> / year (~$12.42/mo)</span>
            </div>
            <ul className="clean-list" style={{ fontSize: "0.93rem" }}>
              <li>Everything in Whole Home (up to 8 cameras)</li>
              <li>Priority setup check-in for camera placement &amp; zones</li>
              <li>Multi-family passkey sharing with granular roles</li>
              <li>30-day unconditional refund guarantee</li>
            </ul>
          </div>
          <div style={{ marginTop: "1.5rem" }}>
            <Link href="/dashboard" className="btn btn-secondary btn-pill" style={{ width: "100%" }}>
              Choose Annual Plan
            </Link>
          </div>
        </div>

        <div className="pricing-card">
          <div>
            <span className="status-badge status-ok" style={{ marginBottom: "0.85rem" }}>
              Agencies &amp; RPM / RTM
            </span>
            <h2 style={{ margin: "0 0 0.4rem" }}>Care Organizations</h2>
            <p className="muted" style={{ marginTop: 0 }}>
              Multi-home dashboard &amp; API access for home-care agencies and providers.
            </p>
            <div style={{ margin: "1.25rem 0" }}>
              <span className="price-figure">Custom</span>
              <span className="muted"> volume pricing</span>
            </div>
            <ul className="clean-list" style={{ fontSize: "0.93rem" }}>
              <li>Multi-tenant organization isolation &amp; role-based access</li>
              <li>Non-biometric visit verification across client homes</li>
              <li>Structured mobility &amp; routine telemetry API (ADR-005)</li>
              <li>Ring, LAN RTSP, or local edge hardware deployment options</li>
            </ul>
          </div>
          <div style={{ marginTop: "1.5rem" }}>
            <Link href="/providers" className="btn btn-secondary btn-pill" style={{ width: "100%" }}>
              Explore Provider Platform
            </Link>
          </div>
        </div>
      </div>

      <WholeHomeSavingsCalculator />

      <div className="card" style={{ marginTop: "1.5rem" }}>
        <span className="page-eyebrow">Camera Requirements</span>
        <h2 style={{ marginTop: 0 }}>Works with the Ring camera already in the room</h2>
        <div className="three-col-grid">
          <div>
            <strong>1. Plug-in indoor camera</strong>
            <p className="small-dim" style={{ margin: "0.3rem 0 0" }}>
              A mains-powered indoor camera (like Ring Indoor Cam 2K) in the primary living room or
              kitchen covers most daily routines reliably.
            </p>
          </div>
          <div>
            <strong>2. Optional hallway or doorbell</strong>
            <p className="small-dim" style={{ margin: "0.3rem 0 0" }}>
              Adding a hallway camera or doorbell unlocks overnight trip tracking, nighttime door
              alerts, and non-biometric caregiver visit logs.
            </p>
          </div>
          <div>
            <strong>3. No vendor lock-in</strong>
            <p className="small-dim" style={{ margin: "0.3rem 0 0" }}>
              HearthGuard works with Ring today and is architected for LAN RTSP/ONVIF cameras and
              local edge hardware next.
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}
