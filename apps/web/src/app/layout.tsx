import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";
import { AppShellHeader } from "@/components/AppShellHeader";
import { AuthProvider } from "@/context/AuthContext";
import "./globals.css";

const appUrl =
  process.env.NEXT_PUBLIC_APP_URL?.trim() ||
  process.env.HEARTHGUARD_PUBLIC_WEB_URL?.trim() ||
  "http://localhost:3000";

export const metadata: Metadata = {
  metadataBase: new URL(appUrl),
  applicationName: "HearthGuard",
  title: "HearthGuard — Senior Safety Monitoring",
  description: "Video-only senior fall detection, live pose ingestion inspector, and family response dashboard.",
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
        <AuthProvider>
          <a href="#main-content" className="skip-link">
            Skip to main content
          </a>
          <AppShellHeader />
          <main id="main-content" className="container main-content" role="main">
            {children}
          </main>
          <footer className="site-footer" role="contentinfo">
            <div className="container">
              <p style={{ margin: 0 }}>
                <strong>Important:</strong> HearthGuard is a general-wellness monitoring tool, not a
                medical device, and <strong>never calls 911 automatically</strong>. Always call
                emergency services directly if someone may be injured.
              </p>
            </div>
          </footer>
        </AuthProvider>
      </body>
    </html>
  );
}
