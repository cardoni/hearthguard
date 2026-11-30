"use client";

import { type FormEvent, type ReactNode, useState } from "react";
import { useAuth } from "@/context/AuthContext";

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
      <div className="card container-narrow" role="status" aria-live="polite">
        <p style={{ margin: 0 }}>Restoring your HearthGuard session...</p>
      </div>
    );
  }

  if (status !== "authenticated") {
    return (
      <section className="container-narrow" aria-labelledby="signin-heading">
        <div className="page-header">
          <div>
            <h1 id="signin-heading">{pageTitle}</h1>
            {pageDescription && <p className="page-subtitle">{pageDescription}</p>}
          </div>
        </div>

        <div className="card">
          <h2 style={{ marginTop: 0 }}>Sign In to Your Home</h2>
          <p className="muted">
            Enter your <strong>Family Passkey</strong> (<code className="code-chip">hg_home_...</code>
            ) or <strong>Platform Admin Key</strong>. Your monitored home and cameras are discovered
            automatically &mdash; no need to know or type a Home ID, and your session stays signed
            in across every section of the app.
          </p>

          <form onSubmit={handleSignIn}>
            <label htmlFor="auth-passkey-input" style={{ display: "block" }}>
              <span className="muted">Family Passkey or Admin Key</span>
              <input
                id="auth-passkey-input"
                type="password"
                className="field-input"
                value={tokenInput}
                onChange={(e) => setTokenInput(e.target.value)}
                placeholder="Paste hg_home_... passkey or Admin Key"
                autoComplete="current-password"
                required
              />
            </label>

            <label
              htmlFor="auth-remember-checkbox"
              className="inline-actions"
              style={{ marginTop: "0.75rem", cursor: "pointer" }}
            >
              <input
                id="auth-remember-checkbox"
                type="checkbox"
                checked={rememberDevice}
                onChange={(e) => setRememberDevice(e.target.checked)}
                style={{ width: 20, height: 20 }}
              />
              <span className="muted">Keep me signed in on this browser across tabs &amp; reloads</span>
            </label>

            <div className="actions-grid" style={{ marginTop: "0.9rem" }}>
              <button
                id="auth-signin-submit"
                type="submit"
                className="btn btn-primary"
                disabled={status === "authenticating"}
              >
                {status === "authenticating" ? "Signing In..." : "Sign In & Discover Homes"}
              </button>
            </div>
          </form>

          {authError && (
            <div className="banner banner-danger" role="alert" style={{ marginTop: "0.9rem" }}>
              {authError}
            </div>
          )}

          <div className="banner" style={{ marginTop: "1rem", marginBottom: 0 }}>
            <strong>Connecting via Ring?</strong> Completing Ring account linking automatically
            creates your home, syncs shared cameras, and provides a 1-click dashboard launch button.
          </div>
        </div>
      </section>
    );
  }

  if (homes.length === 0) {
    const canCreate = principal?.role === "super_admin" || principal?.role === "org_admin";
    return (
      <section className="container-narrow" aria-labelledby="onboarding-heading">
        <div className="card">
          <h1 id="onboarding-heading" style={{ marginTop: 0 }}>
            Set Up Your First Monitored Home
          </h1>
          <p className="muted">
            You are signed in as <strong>{principal?.label}</strong> ({principal?.role}), and no
            homes have been provisioned yet. Either link your Ring account from the Ring app, or
            create a home below to start configuring cameras, zones, and live pipeline tests.
          </p>

          {canCreate && (
            <form onSubmit={handleCreateFirstHome}>
              <div className="actions-grid two-col">
                <label htmlFor="onboard-home-name">
                  <span className="muted">Home Display Name</span>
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
              <div className="actions-grid" style={{ marginTop: "0.85rem" }}>
                <button
                  id="onboard-create-btn"
                  type="submit"
                  className="btn btn-primary"
                  disabled={provisioning}
                >
                  {provisioning ? "Creating Home..." : "Create Home & Open Dashboard"}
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
    );
  }

  return <>{children}</>;
}
