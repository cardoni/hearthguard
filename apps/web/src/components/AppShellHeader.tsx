"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useAuth } from "@/context/AuthContext";
import { useTheme } from "@/context/ThemeContext";
import { formatRoleLabel } from "@/lib/humanize";

const PUBLIC_PATHS = new Set(["/", "/features", "/privacy", "/pricing", "/providers"]);

const MARKETING_LINKS = [
  { href: "/features", label: "Features" },
  { href: "/privacy", label: "Privacy" },
  { href: "/pricing", label: "Pricing" },
  { href: "/providers", label: "For Providers" },
];

const APP_NAV_ITEMS: { href: string; label: string; shortLabel: string; id: string }[] = [
  { href: "/dashboard", label: "Today", shortLabel: "Today", id: "nav-dashboard" },
  { href: "/ask", label: "Ask", shortLabel: "Ask", id: "nav-ask" },
  { href: "/trends", label: "Trends", shortLabel: "Trends", id: "nav-trends" },
  { href: "/incidents", label: "Alerts", shortLabel: "Alerts", id: "nav-incidents" },
  { href: "/care", label: "Care & Rules", shortLabel: "Care", id: "nav-care" },
  { href: "/setup", label: "Setup", shortLabel: "Setup", id: "nav-setup" },
  { href: "/setup/zones", label: "Rooms & Zones", shortLabel: "Zones", id: "nav-zones" },
  { href: "/agency", label: "Fleet", shortLabel: "Fleet", id: "nav-agency" },
  { href: "/legal", label: "Privacy", shortLabel: "Privacy", id: "nav-legal" },
];

const MOBILE_TABS = [
  { href: "/dashboard", label: "Today", glyph: "☀" },
  { href: "/ask", label: "Ask", glyph: "✦" },
  { href: "/trends", label: "Trends", glyph: "↗" },
  { href: "/incidents", label: "Alerts", glyph: "●" },
  { href: "/care", label: "Care", glyph: "♡" },
];

export function AppShellHeader() {
  const pathname = usePathname() || "/";
  const { status, principal, homes, activeHomeId, activeHome, setActiveHomeId, signOut } =
    useAuth();
  const { theme, toggleTheme } = useTheme();

  const isPublicPage = PUBLIC_PATHS.has(pathname);
  const isAckPage = pathname.startsWith("/ack/");
  const openIncidents = activeHome?.open_incident_count ?? 0;

  return (
    <>
      <header className="site-header" role="banner">
        <div className="container">
          <div className="header-inner">
            <Link href={isPublicPage ? "/" : "/dashboard"} className="brand" id="nav-brand-home">
              <img
                src="/icons/icon.svg"
                alt=""
                width={34}
                height={34}
                className="brand-icon"
                aria-hidden="true"
              />
              <span>
                Hearth<span className="brand-guard">Guard</span>
              </span>
            </Link>

            {isPublicPage ? (
              <>
                <nav className="marketing-nav" aria-label="Product navigation">
                  {MARKETING_LINKS.map((item) => {
                    const active = pathname === item.href;
                    return (
                      <Link
                        key={item.href}
                        href={item.href}
                        className={`marketing-nav-link ${active ? "marketing-nav-link-active" : ""}`}
                        aria-current={active ? "page" : undefined}
                      >
                        {item.label}
                      </Link>
                    );
                  })}
                </nav>

                <div className="header-controls">
                  <button
                    type="button"
                    className="theme-toggle-btn"
                    onClick={toggleTheme}
                    aria-label={`Switch to ${theme === "day" ? "calm night" : "daylight"} theme`}
                    title="Toggle Daylight / Calm Night Mode"
                  >
                    {theme === "day" ? "Night" : "Daylight"}
                  </button>
                  {status === "authenticated" ? (
                    <Link href="/dashboard" className="btn btn-primary btn-sm btn-pill">
                      Open Family App &rarr;
                    </Link>
                  ) : (
                    <>
                      <Link href="/dashboard" className="btn btn-ghost btn-sm btn-pill">
                        Sign In
                      </Link>
                      <Link href="/pricing" className="btn btn-primary btn-sm btn-pill">
                        Start Free Trial
                      </Link>
                    </>
                  )}
                </div>
              </>
            ) : (
              <div className="header-controls">
                <span className="privacy-pill" aria-label="Video only, zero audio, zero biometrics">
                  Video-Only &bull; Faces Blurred
                </span>

                <button
                  type="button"
                  className="theme-toggle-btn"
                  onClick={toggleTheme}
                  aria-label={`Switch to ${theme === "day" ? "calm night" : "daylight"} theme`}
                >
                  {theme === "day" ? "Night" : "Daylight"}
                </button>

                {status === "authenticated" && principal && (
                  <>
                    {homes.length > 0 && (
                      <select
                        id="header-home-switcher"
                        className="home-switcher-select"
                        value={activeHomeId ?? ""}
                        onChange={(e) => setActiveHomeId(e.target.value)}
                        aria-label="Select monitored home"
                      >
                        {homes.map((h) => (
                          <option key={h.home_id} value={h.home_id}>
                            {h.display_name} ({h.camera_count} cam{h.camera_count === 1 ? "" : "s"})
                          </option>
                        ))}
                      </select>
                    )}

                    <span className="session-pill" title={`Signed in as ${principal.label}`}>
                      {formatRoleLabel(principal.role)}
                    </span>

                    <button
                      type="button"
                      id="header-signout-btn"
                      className="btn btn-secondary btn-sm btn-pill"
                      onClick={signOut}
                    >
                      Sign Out
                    </button>
                  </>
                )}
              </div>
            )}
          </div>

          {!isPublicPage && !isAckPage && (
            <div className="app-nav-bar">
              <nav aria-label="Family workspace navigation" className="nav-links">
                {APP_NAV_ITEMS.map((item) => {
                  const isActive =
                    pathname === item.href || pathname.startsWith(`${item.href}/`);
                  return (
                    <Link
                      key={item.href}
                      id={item.id}
                      href={item.href}
                      className={`nav-link ${isActive ? "nav-link-active" : ""}`}
                      aria-current={isActive ? "page" : undefined}
                    >
                      <span>{item.label}</span>
                      {item.href === "/incidents" && openIncidents > 0 && (
                        <span
                          className="nav-badge-danger"
                          aria-label={`${openIncidents} open safety alerts`}
                        >
                          {openIncidents}
                        </span>
                      )}
                    </Link>
                  );
                })}
                <Link
                  id="nav-ingestion"
                  href="/ingestion"
                  className={`nav-link nav-link-secondary ${
                    pathname === "/ingestion" ? "nav-link-active" : ""
                  }`}
                  aria-current={pathname === "/ingestion" ? "page" : undefined}
                >
                  System Diagnostics
                </Link>
                {principal?.is_platform_owner && (
                  <Link
                    id="nav-admin"
                    href="/admin"
                    className={`nav-link nav-link-secondary ${
                      pathname === "/admin" || pathname.startsWith("/admin/")
                        ? "nav-link-active"
                        : ""
                    }`}
                    aria-current={pathname === "/admin" ? "page" : undefined}
                  >
                    Platform Admin
                  </Link>
                )}
              </nav>
            </div>
          )}
        </div>
      </header>

      {!isPublicPage && !isAckPage && status === "authenticated" && (
        <nav className="mobile-bottom-nav" aria-label="Mobile quick navigation">
          {MOBILE_TABS.map((tab) => {
            const active = pathname === tab.href || pathname.startsWith(`${tab.href}/`);
            return (
              <Link
                key={tab.href}
                href={tab.href}
                className={`mobile-tab ${active ? "mobile-tab-active" : ""}`}
                aria-current={active ? "page" : undefined}
              >
                <span aria-hidden="true" style={{ fontSize: "1.05rem", lineHeight: 1 }}>
                  {tab.glyph}
                </span>
                <span>{tab.label}</span>
                {tab.href === "/incidents" && openIncidents > 0 && (
                  <span
                    className="nav-badge-danger"
                    style={{ position: "absolute", top: 4, right: 10 }}
                  >
                    {openIncidents}
                  </span>
                )}
              </Link>
            );
          })}
        </nav>
      )}
    </>
  );
}
