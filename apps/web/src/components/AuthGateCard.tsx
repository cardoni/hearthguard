"use client";

import Link from "next/link";
import { type FormEvent, type ReactNode, useState } from "react";
import { useAuth } from "@/context/AuthContext";
import { formatRoleLabel } from "@/lib/humanize";

interface Props {
  pageTitle: string;
  pageDescription?: string;
  children: ReactNode;
}

const COMMON_TIMEZONES = [
  "America/Los_Angeles",
  "America/Denver",
  "America/Chicago",
  "America/New_York",
  "America/Phoenix",
  "America/Anchorage",
  "Pacific/Honolulu",
  "UTC",
];

export function AuthenticatedPageGate({ pageTitle, pageDescription, children }: Props) {
  const { status, authError, homes, principal, signIn, provisionHome } = useAuth();
  const [tokenInput, setTokenInput] = useState("");
  const [rememberDevice, setRememberDevice] = useState(true);
  const [newHomeName, setNewHomeName] = useState("Main Residence");
  const [newHomeTz, setNewHomeTz] = useState("America/Los_Angeles");
  const [provisioning, setProvisioning] = useState(false);
  const [provisionErr, setProvisionErr] = useState<string | null>(null);

  async function handleSignIn(e: FormEvent) {
    e.preventDefault();
    await signIn(tokenInput, rememberDevice);
  }

  async function handleCreateFirstHome(e: FormEvent) {
    e.preventDefault();
    if (!newHomeName.trim()) return;
    setProvisioning(true);
    setProvisionErr(null);
    try {
      await provisionHome(newHomeName.trim(), newHomeTz);
    } catch (err: unknown) {
      setProvisionErr(err instanceof Error ? err.message : "Failed to create home.");
    } finally {
      setProvisioning(false);
    }
  }

  if (status === "initializing") {
    return (
      <div className="container main-content">
        <div className="card container-narrow" role="status" aria-live="polite">
          <p style={{ margin: 0 }}>Opening your HearthGuard home...</p>
        </div>
      </div>
    );
  }

  if (status !== "authenticated") {
    return (
      <div className="container main-content">
        <section className="container-narrow" aria-labelledby="signin-heading">
          <div className="page-header">
            <div>
              <span className="page-eyebrow">Family Access</span>
              <h1 id="signin-heading">{pageTitle}</h1>
              {pageDescription && <p className="page-subtitle">{pageDescription}</p>}
            </div>
          </div>

          <div className="card-elevated">
            <h2 style={{ marginTop: 0 }}>Sign in to your home</h2>
            <p className="muted">
              Enter your <strong>Family Passkey</strong> (<code className="code-chip">hg_home_...</code>
              ) or administrator access key. Your home and cameras appear automatically &mdash; no
              IDs to look up.
            </p>

            <form onSubmit={handleSignIn}>
              <label htmlFor="auth-passkey-input" style={{ display: "block" }}>
                <span className="muted">Family Passkey or Access Key</span>
                <input
                  id="auth-passkey-input"
                  type="password"
                  className="field-input"
                  value={tokenInput}
                  onChange={(e) => setTokenInput(e.target.value)}
                  placeholder="Paste your passkey..."
                  autoComplete="current-password"
                  required
                />
              </label>

              <label
                htmlFor="auth-remember-checkbox"
                className="inline-actions"
                style={{ marginTop: "0.85rem", cursor: "pointer" }}
              >
                <input
                  id="auth-remember-checkbox"
                  type="checkbox"
                  checked={rememberDevice}
                  onChange={(e) => setRememberDevice(e.target.checked)}
                  style={{ width: 20, height: 20, accentColor: "var(--brand-terracotta)" }}
                />
                <span className="muted">Keep me signed in on this browser</span>
              </label>

              <div className="actions-grid" style={{ marginTop: "1rem" }}>
                <button
                  id="auth-signin-submit"
                  type="submit"
                  className="btn btn-primary btn-pill"
                  disabled={status === "authenticating"}
                >
                  {status === "authenticating" ? "Signing in..." : "Sign In to My Home"}
                </button>
              </div>
            </form>

            {authError && (
              <div className="banner banner-danger" role="alert" style={{ marginTop: "1rem" }}>
                {authError}
              </div>
            )}

            <div className="banner" style={{ marginTop: "1.1rem", marginBottom: 0 }}>
              <strong>Connecting through Ring?</strong> Linking HearthGuard in the Ring App Store
              automatically sets up your home, syncs shared cameras, and opens your dashboard in one
              tap. <Link href="/features">See how it works &rarr;</Link>
            </div>
          </div>
        </section>
      </div>
    );
  }

  if (homes.length === 0) {
    const canCreate = principal?.role === "super_admin" || principal?.role === "org_admin";
    return (
      <div className="container main-content">
        <section className="container-narrow" aria-labelledby="onboarding-heading">
          <div className="card-elevated">
            <span className="page-eyebrow">Welcome to HearthGuard</span>
            <h1 id="onboarding-heading" style={{ marginTop: 0 }}>
              Set up your first monitored home
            </h1>
            <p className="muted">
              You are signed in as <strong>{principal?.label}</strong> (
              {formatRoleLabel(principal?.role)}). Name the home below to start connecting Ring
              cameras, setting up room zones, and choosing what alerts matter to your family.
            </p>

            {canCreate && (
              <form onSubmit={handleCreateFirstHome}>
                <div className="actions-grid two-col">
                  <label htmlFor="onboard-home-name">
                    <span className="muted">Home Name</span>
                    <input
                      id="onboard-home-name"
                      type="text"
                      className="field-input"
                      value={newHomeName}
                      onChange={(e) => setNewHomeName(e.target.value)}
                      required
                    />
                  </label>
                  <label htmlFor="onboard-home-tz">
                    <span className="muted">Local Timezone</span>
                    <select
                      id="onboard-home-tz"
                      className="field-input"
                      value={newHomeTz}
                      onChange={(e) => setNewHomeTz(e.target.value)}
                    >
                      {COMMON_TIMEZONES.map((tz) => (
                        <option key={tz} value={tz}>
                          {tz}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>
                <div className="actions-grid" style={{ marginTop: "1rem" }}>
                  <button
                    id="onboard-create-btn"
                    type="submit"
                    className="btn btn-primary btn-pill"
                    disabled={provisioning}
                  >
                    {provisioning ? "Creating Home..." : "Create Home & Open Today View"}
                  </button>
                </div>
                {provisionErr && (
                  <div className="banner banner-danger" role="alert" style={{ marginTop: "0.75rem" }}>
                    {provisionErr}
                  </div>
                )}
              </form>
            )}
          </div>
        </section>
      </div>
    );
  }

  return <div className="container main-content has-mobile-nav">{children}</div>;
}
