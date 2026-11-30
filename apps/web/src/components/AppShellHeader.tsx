"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useAuth } from "@/context/AuthContext";

const NAV_ITEMS: { href: string; label: string; id: string }[] = [
  { href: "/dashboard", label: "Overview", id: "nav-dashboard" },
  { href: "/ingestion", label: "Live Ingestion", id: "nav-ingestion" },
  { href: "/incidents", label: "Incidents", id: "nav-incidents" },
  { href: "/care", label: "Care & Passkeys", id: "nav-care" },
  { href: "/setup/zones", label: "Camera Zones", id: "nav-zones" },
  { href: "/legal", label: "Privacy & Consent", id: "nav-legal" },
];

export function AppShellHeader() {
  const pathname = usePathname();
  const { status, principal, homes, activeHomeId, activeHome, setActiveHomeId, signOut } =
    useAuth();

  const openIncidents = activeHome?.open_incident_count ?? 0;

  return (
    <header className="site-header" role="banner">
      <div className="container">
        <div className="header-inner">
          <Link href="/" className="brand" id="nav-brand-home">
            <img
              src="/icons/icon.svg"
              alt=""
              width={32}
              height={32}
              className="brand-icon"
              aria-hidden="true"
            />
            <span>
              Hearth<span className="brand-guard">Guard</span>
            </span>
          </Link>

          <div className="header-controls">
            <span className="privacy-pill" aria-label="Video only, zero audio capture">
              Video-Only &bull; Faces Blurred
            </span>

            {status === "authenticated" && principal && (
              <>
                {homes.length > 0 && (
                  <label htmlFor="header-home-switcher" className="inline-actions">
                    <span className="small-dim">Home:</span>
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
                  </label>
                )}

                <span className="session-pill" title={`Signed in as ${principal.label}`}>
                  {principal.role}
                </span>

                <button
                  type="button"
                  id="header-signout-btn"
                  className="btn btn-secondary btn-sm"
                  onClick={signOut}
                >
                  Sign Out
                </button>
              </>
            )}
          </div>
        </div>

        <nav aria-label="Primary navigation" className="nav-links">
          {NAV_ITEMS.map((item) => {
            const isActive =
              pathname === item.href ||
              (item.href !== "/" && pathname?.startsWith(`${item.href}/`));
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
                  <span className="nav-badge-danger" aria-label={`${openIncidents} open incidents`}>
                    {openIncidents}
                  </span>
                )}
              </Link>
            );
          })}
        </nav>
      </div>
    </header>
  );
}
