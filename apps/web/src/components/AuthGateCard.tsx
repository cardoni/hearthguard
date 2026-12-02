"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { type FormEvent, type ReactNode, useEffect, useState } from "react";
import { useAuth } from "@/context/AuthContext";
import { type OAuthProvidersStatus, fetchOAuthProviders } from "@/lib/api";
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

function GoogleMark() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" aria-hidden="true">
      <path
        fill="#4285F4"
        d="M23.49 12.27c0-.79-.07-1.54-.19-2.27H12v4.51h6.47a5.53 5.53 0 0 1-2.4 3.63v3.02h3.88c2.27-2.09 3.54-5.17 3.54-8.89Z"
      />
      <path
        fill="#34A853"
        d="M12 24c3.24 0 5.95-1.07 7.94-2.91l-3.88-3.02c-1.07.72-2.45 1.15-4.06 1.15-3.12 0-5.77-2.11-6.71-4.95H1.29v3.11A12 12 0 0 0 12 24Z"
      />
      <path
        fill="#FBBC05"
        d="M5.29 14.27a7.2 7.2 0 0 1 0-4.54V6.62H1.29a12 12 0 0 0 0 10.76l4-3.11Z"
      />
      <path
        fill="#EA4335"
        d="M12 4.78c1.76 0 3.34.61 4.59 1.79l3.44-3.44C17.95 1.19 15.24 0 12 0A12 12 0 0 0 1.29 6.62l4 3.11c.94-2.84 3.59-4.95 6.71-4.95Z"
      />
    </svg>
  );
}

function AppleMark() {
  return (
    <svg width="19" height="19" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path d="M16.365 1.43c0 1.14-.46 2.24-1.26 3.04-.84.84-2.14 1.48-3.3 1.38-.15-1.1.38-2.26 1.19-3.09.85-.86 2.25-1.47 3.37-1.33Zm4.41 16.06c-.39.9-.86 1.73-1.42 2.48-.75 1.01-1.37 1.71-1.85 2.11-.74.66-1.53 1-2.38 1.02-.61 0-1.34-.17-2.2-.53-.86-.35-1.65-.53-2.37-.53-.76 0-1.57.18-2.44.53-.87.36-1.57.55-2.11.57-.81.03-1.62-.32-2.43-1.06-.52-.44-1.17-1.17-1.94-2.19-.83-1.1-1.51-2.38-2.05-3.83-.57-1.56-.86-3.07-.86-4.53 0-1.68.42-3.13 1.26-4.35.66-.96 1.54-1.72 2.64-2.27 1.1-.55 2.29-.84 3.56-.86.7 0 1.62.22 2.75.64 1.13.43 1.86.65 2.19.65.24 0 1.05-.26 2.42-.77 1.29-.47 2.38-.66 3.27-.58 2.42.19 4.24 1.15 5.45 2.86-2.16 1.31-3.23 3.15-3.21 5.5.02 1.84.69 3.37 2.02 4.59.6.56 1.29.99 2.07 1.3-.17.5-.35.98-.56 1.44Z" />
    </svg>
  );
}

export function AuthenticatedPageGate({ pageTitle, pageDescription, children }: Props) {
  const pathname = usePathname() || "/dashboard";
  const { status, authError, homes, principal, signIn, provisionHome } = useAuth();
  const [providers, setProviders] = useState<OAuthProvidersStatus | null>(null);
  const [oauthNotice, setOauthNotice] = useState<string | null>(null);
  const [showPasskeyForm, setShowPasskeyForm] = useState(false);
  const [tokenInput, setTokenInput] = useState("");
  const [rememberDevice, setRememberDevice] = useState(true);
  const [newHomeName, setNewHomeName] = useState("Main Residence");
  const [newHomeTz, setNewHomeTz] = useState("America/Los_Angeles");
  const [provisioning, setProvisioning] = useState(false);
  const [provisionErr, setProvisionErr] = useState<string | null>(null);

  useEffect(() => {
    if (status === "authenticated") return;
    let cancelled = false;
    fetchOAuthProviders()
      .then((res) => {
        if (!cancelled) setProviders(res);
      })
      .catch(() => {
        // Fallback silently if status endpoint is temporarily unreachable
      });
    return () => {
      cancelled = true;
    };
  }, [status]);

  function handleOAuthStart(provider: "google" | "apple") {
    setOauthNotice(null);
    const configured = provider === "google" ? providers?.google.enabled : providers?.apple.enabled;
    if (providers && !configured) {
      setOauthNotice(
        `${provider === "google" ? "Google" : "Apple"} Sign-In needs its developer credentials set on the backend server before it can open. You can still sign in below with a Family Passkey or Admin Key.`
      );
      return;
    }
    const nextParam = encodeURIComponent(pathname || "/dashboard");
    window.location.assign(`/api/auth/oauth/start/${provider}?next=${nextParam}`);
  }

  async function handleSignIn(e: FormEvent) {
    e.preventDefault();
    setOauthNotice(null);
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
    const googleEnabled = providers?.google.enabled ?? true;
    const appleEnabled = providers?.apple.enabled ?? true;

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
            <p className="muted" style={{ marginBottom: 0 }}>
              Use your invited <strong>Google</strong> or <strong>Apple</strong> account. New
              public sign-ups aren&apos;t open yet &mdash; HearthGuard verifies your email against
              your family&apos;s authorized list automatically.
            </p>

            <div className="oauth-btn-stack">
              <button
                id="oauth-signin-google"
                type="button"
                className="oauth-btn oauth-btn-google"
                onClick={() => handleOAuthStart("google")}
                disabled={status === "authenticating"}
              >
                <GoogleMark />
                <span>Continue with Google</span>
                {providers && !googleEnabled && (
                  <span className="oauth-status-pill">Keys Needed</span>
                )}
              </button>

              <button
                id="oauth-signin-apple"
                type="button"
                className="oauth-btn oauth-btn-apple"
                onClick={() => handleOAuthStart("apple")}
                disabled={status === "authenticating"}
              >
                <AppleMark />
                <span>Continue with Apple</span>
                {providers && !appleEnabled && (
                  <span className="oauth-status-pill">Keys Needed</span>
                )}
              </button>
            </div>

            {oauthNotice && (
              <div className="banner" role="status" style={{ marginTop: "1rem", marginBottom: 0 }}>
                {oauthNotice}
              </div>
            )}

            {authError && (
              <div className="banner banner-danger" role="alert" style={{ marginTop: "1rem" }}>
                {authError}
              </div>
            )}

            <div className="auth-divider">
              <span>or</span>
            </div>

            <div className="auth-passkey-disclosure">
              <button
                id="toggle-passkey-signin"
                type="button"
                className="auth-passkey-toggle"
                aria-expanded={showPasskeyForm}
                onClick={() => setShowPasskeyForm((prev) => !prev)}
              >
                {showPasskeyForm
                  ? "Hide Family Passkey / Admin Key"
                  : "Have a Family Passkey or Admin Key?"}
              </button>

              {showPasskeyForm && (
                <form onSubmit={handleSignIn} style={{ marginTop: "1rem" }}>
                  <p className="small-dim" style={{ marginTop: 0 }}>
                    Enter your <strong>Family Passkey</strong> (
                    <code className="code-chip">hg_home_...</code>) or administrator access key.
                  </p>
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
                      {status === "authenticating" ? "Signing in..." : "Sign In with Passkey"}
                    </button>
                  </div>
                </form>
              )}
            </div>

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
