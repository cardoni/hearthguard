import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";
import "./globals.css";

export const metadata: Metadata = {
  title: "HearthGuard — Senior Safety Monitoring",
  description: "Video-only senior fall detection and family response dashboard.",
  manifest: "/manifest.json",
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
          <div className="container header-inner">
            <span className="brand">HearthGuard</span>
            <span className="privacy-pill" aria-label="Video only, zero audio capture">
              Video-Only &bull; Faces Blurred
            </span>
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
