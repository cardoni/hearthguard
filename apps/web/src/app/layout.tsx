import type { Metadata, Viewport } from "next";
import { Fraunces, Plus_Jakarta_Sans } from "next/font/google";
import type { ReactNode } from "react";
import { AppShellHeader } from "@/components/AppShellHeader";
import { SiteFooter } from "@/components/SiteFooter";
import { AuthProvider } from "@/context/AuthContext";
import { ThemeProvider } from "@/context/ThemeContext";
import "./globals.css";

const displayFont = Fraunces({
  subsets: ["latin"],
  weight: ["500", "600", "700"],
  variable: "--font-display",
  display: "swap",
});

const sansFont = Plus_Jakarta_Sans({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-sans",
  display: "swap",
});

const appUrl =
  process.env.NEXT_PUBLIC_APP_URL?.trim() ||
  process.env.HEARTHGUARD_PUBLIC_WEB_URL?.trim() ||
  "http://localhost:3000";

export const metadata: Metadata = {
  metadataBase: new URL(appUrl),
  applicationName: "HearthGuard",
  title: {
    default: "HearthGuard — Calm Fall Detection & Daily Reassurance for Aging Parents",
    template: "%s · HearthGuard",
  },
  description:
    "Video-only fall & long-lie detection, night awareness, daily summaries, and Ask HearthGuard for Ring cameras. Zero audio, zero facial recognition, flat whole-home pricing.",
  manifest: "/manifest.json",
  appleWebApp: {
    capable: true,
    title: "HearthGuard",
    statusBarStyle: "default",
  },
  openGraph: {
    type: "website",
    siteName: "HearthGuard",
    title: "HearthGuard — Calm Fall Detection & Daily Reassurance",
    description:
      "Video-only fall & long-lie detection, daily reassurance, and multi-week routine trends on the Ring cameras already at home. Zero audio, zero biometrics.",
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
    title: "HearthGuard — Calm Fall Detection & Daily Reassurance",
    description:
      "Video-only fall & long-lie detection, daily reassurance, and Ask HearthGuard. Zero audio, faces blurred first, zero facial recognition.",
    images: ["/og-image.png"],
  },
};

export const viewport: Viewport = {
  themeColor: "#faf7f2",
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en" data-theme="day" className={`${displayFont.variable} ${sansFont.variable}`}>
      <body>
        <ThemeProvider>
          <AuthProvider>
            <a href="#main-content" className="skip-link">
              Skip to main content
            </a>
            <AppShellHeader />
            <main id="main-content" role="main">
              {children}
            </main>
            <SiteFooter />
          </AuthProvider>
        </ThemeProvider>
      </body>
    </html>
  );
}
