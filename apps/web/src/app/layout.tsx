import type { Metadata, Viewport } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import "./globals.css";

const appUrl =
  process.env.NEXT_PUBLIC_APP_URL?.trim() ||
  process.env.HEARTHGUARD_PUBLIC_WEB_URL?.trim() ||
  "http://localhost:3000";

export const metadata: Metadata = {
  metadataBase: new URL(appUrl),
  applicationName: "HearthGuard",
  title: "HearthGuard — Senior Safety Monitoring",
  description: "Video-only senior fall detection and family response dashboard.",
  manifest: "/manifest.json",
  appleWebApp: {
    capable: true,
    title: "HearthGuard",
    statusBarStyle: "black-translucent",
  },
  openGraph: {
    type: "website",
    siteName: "HearthGuard",
    title: "HearthGuard — Senior Safety Monitoring",
    description:
      "Video-only senior fall detection and family response dashboard. Zero audio capture, faces blurred.",
    images: [
      {
        url: "/og-image.png",
        width: 1200,
        height: 630,
        alt: "HearthGuard — Video-only senior safety monitoring",
      },
    ],
  },
  twitter: {
    card: "summary_large_image",
    title: "HearthGuard — Senior Safety Monitoring",
    description:
      "Video-only senior fall detection and family response dashboard. Zero audio capture, faces blurred.",
    images: ["/og-image.png"],
  },
};

export const viewport: Viewport = {
  themeColor: "#0b1120",
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <a href="#main-content" className="skip-link">
          Skip to main content
        </a>
        <header className="site-header" role="banner">
          <div className="container">
            <div className="header-inner">
              <Link href="/" className="brand" style={{ color: "inherit", textDecoration: "none" }}>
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
              <span className="privacy-pill" aria-label="Video only, zero audio capture">
                Video-Only &bull; Faces Blurred
              </span>
            </div>
            <nav aria-label="Primary navigation" className="nav-links">
              <Link href="/dashboard" className="nav-link">
                Dashboard
              </Link>
              <Link href="/setup/zones" className="nav-link">
                Zones
              </Link>
              <Link href="/legal" className="nav-link">
                Privacy &amp; Consent
              </Link>
            </nav>
          </div>
        </header>
        <main id="main-content" className="container main-content" role="main">
          {children}
        </main>
        <footer className="site-footer" role="contentinfo">
          <div className="container">
            <p>
              <strong>Important:</strong> HearthGuard is a general-wellness monitoring tool, not a
              medical device, and <strong>never calls 911 automatically</strong>. Always call
              emergency services directly if someone may be injured.
            </p>
          </div>
        </footer>
      </body>
    </html>
  );
}
