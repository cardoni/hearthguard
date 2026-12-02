"use client";

import {
  type ReactNode,
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import {
  type SessionHomeSummary,
  type SessionPrincipal,
  completeOAuthHandoff,
  createHome,
  fetchAuthSession,
} from "@/lib/api";

const STORAGE_TOKEN_KEY = "hearthguard_session_token_v1";
const STORAGE_HOME_KEY = "hearthguard_active_home_v1";

export type AuthStatus = "initializing" | "signed_out" | "authenticating" | "authenticated";

interface AuthContextValue {
  status: AuthStatus;
  accessToken: string;
  principal: SessionPrincipal | null;
  homes: SessionHomeSummary[];
  activeHomeId: string | null;
  activeHome: SessionHomeSummary | null;
  authError: string | null;
  signIn: (rawToken: string, rememberDevice?: boolean) => Promise<boolean>;
  signOut: () => void;
  setActiveHomeId: (homeId: string) => void;
  refreshSession: () => Promise<void>;
  provisionHome: (displayName: string, timezone: string) => Promise<string>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function chooseBestHome(
  homes: SessionHomeSummary[],
  preferredId: string | null
): string | null {
  if (homes.length === 0) return null;
  if (preferredId && homes.some((h) => h.home_id === preferredId)) {
    return preferredId;
  }
  const withRing = homes.find((h) => h.ring_linked || h.camera_count > 0);
  return (withRing ?? homes[0])?.home_id ?? null;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<AuthStatus>("initializing");
  const [accessToken, setAccessToken] = useState<string>("");
  const [principal, setPrincipal] = useState<SessionPrincipal | null>(null);
  const [homes, setHomes] = useState<SessionHomeSummary[]>([]);
  const [activeHomeId, setActiveHomeIdState] = useState<string | null>(null);
  const [authError, setAuthError] = useState<string | null>(null);

  const applyValidatedSession = useCallback(
    (
      token: string,
      nextPrincipal: SessionPrincipal,
      nextHomes: SessionHomeSummary[],
      preferredHomeId: string | null,
      rememberDevice: boolean
    ) => {
      const chosen = chooseBestHome(nextHomes, preferredHomeId);
      setAccessToken(token);
      setPrincipal(nextPrincipal);
      setHomes(nextHomes);
      setActiveHomeIdState(chosen);
      setStatus("authenticated");
      setAuthError(null);

      try {
        if (rememberDevice) {
          window.localStorage.setItem(STORAGE_TOKEN_KEY, token);
          if (chosen) window.localStorage.setItem(STORAGE_HOME_KEY, chosen);
        } else {
          window.sessionStorage.setItem(STORAGE_TOKEN_KEY, token);
          if (chosen) window.sessionStorage.setItem(STORAGE_HOME_KEY, chosen);
        }
      } catch {
        // Ignore storage quota / private-mode restrictions
      }
    },
    []
  );

  const signIn = useCallback(
    async (rawToken: string, rememberDevice = true): Promise<boolean> => {
      const clean = rawToken.replace(/^Bearer\s+/i, "").trim();
      if (!clean) {
        setAuthError("Enter a Family Passkey (hg_home_...) or Admin Key.");
        return false;
      }
      setStatus("authenticating");
      setAuthError(null);
      try {
        const session = await fetchAuthSession(clean);
        let savedHome: string | null = null;
        try {
          savedHome =
            window.localStorage.getItem(STORAGE_HOME_KEY) ||
            window.sessionStorage.getItem(STORAGE_HOME_KEY);
        } catch {
          savedHome = null;
        }
        applyValidatedSession(
          clean,
          session.principal,
          session.homes,
          savedHome,
          rememberDevice
        );
        return true;
      } catch (err: unknown) {
        setStatus("signed_out");
        setAuthError(err instanceof Error ? err.message : "Authentication failed.");
        return false;
      }
    },
    [applyValidatedSession]
  );

  const signOut = useCallback(() => {
    setAccessToken("");
    setPrincipal(null);
    setHomes([]);
    setActiveHomeIdState(null);
    setAuthError(null);
    setStatus("signed_out");
    try {
      window.localStorage.removeItem(STORAGE_TOKEN_KEY);
      window.localStorage.removeItem(STORAGE_HOME_KEY);
      window.sessionStorage.removeItem(STORAGE_TOKEN_KEY);
      window.sessionStorage.removeItem(STORAGE_HOME_KEY);
    } catch {
      // ignore
    }
  }, []);

  const setActiveHomeId = useCallback((homeId: string) => {
    setActiveHomeIdState(homeId);
    try {
      if (window.localStorage.getItem(STORAGE_TOKEN_KEY)) {
        window.localStorage.setItem(STORAGE_HOME_KEY, homeId);
      } else {
        window.sessionStorage.setItem(STORAGE_HOME_KEY, homeId);
      }
    } catch {
      // ignore
    }
  }, []);

  const refreshSession = useCallback(async () => {
    if (!accessToken) return;
    const session = await fetchAuthSession(accessToken);
    setPrincipal(session.principal);
    setHomes(session.homes);
    setActiveHomeIdState((prev) => chooseBestHome(session.homes, prev));
  }, [accessToken]);

  const provisionHome = useCallback(
    async (displayName: string, timezone: string): Promise<string> => {
      const created = await createHome({ display_name: displayName, timezone }, accessToken);
      const session = await fetchAuthSession(accessToken);
      setPrincipal(session.principal);
      setHomes(session.homes);
      setActiveHomeId(created.home_id);
      return created.home_id;
    },
    [accessToken, setActiveHomeId]
  );

  // Restore saved session, OAuth `?oauth_code=...` callback, or 1-click `#token=...` invite link
  useEffect(() => {
    let cancelled = false;
    async function bootstrap() {
      let oauthCode = "";
      let oauthError = "";
      if (typeof window !== "undefined" && window.location.search) {
        const searchParams = new URLSearchParams(window.location.search);
        oauthCode = (searchParams.get("oauth_code") || "").trim();
        oauthError = (searchParams.get("auth_error") || "").trim();
        if (oauthCode || oauthError) {
          searchParams.delete("oauth_code");
          searchParams.delete("auth_error");
          const remaining = searchParams.toString();
          window.history.replaceState(
            null,
            "",
            window.location.pathname + (remaining ? `?${remaining}` : "") + window.location.hash
          );
        }
      }

      let hashToken = "";
      if (typeof window !== "undefined" && window.location.hash.includes("token=")) {
        const params = new URLSearchParams(window.location.hash.replace(/^#/, ""));
        hashToken = (params.get("token") || "").trim();
        // Immediately scrub token from browser URL bar & history
        window.history.replaceState(
          null,
          "",
          window.location.pathname + window.location.search
        );
      }

      let storedToken = "";
      let storedHome: string | null = null;
      let fromLocal = true;
      try {
        const localTok = window.localStorage.getItem(STORAGE_TOKEN_KEY);
        const sessTok = window.sessionStorage.getItem(STORAGE_TOKEN_KEY);
        if (localTok) {
          storedToken = localTok;
          fromLocal = true;
        } else if (sessTok) {
          storedToken = sessTok;
          fromLocal = false;
        }
        storedHome =
          window.localStorage.getItem(STORAGE_HOME_KEY) ||
          window.sessionStorage.getItem(STORAGE_HOME_KEY);
      } catch {
        storedToken = "";
      }

      if (oauthError) {
        if (!cancelled) {
          setStatus("signed_out");
          setAuthError(oauthError);
        }
        return;
      }

      let oauthToken = "";
      if (oauthCode) {
        try {
          const redeemed = await completeOAuthHandoff(oauthCode);
          oauthToken = redeemed.access_token;
        } catch (err: unknown) {
          if (!cancelled) {
            setStatus("signed_out");
            setAuthError(err instanceof Error ? err.message : "Sign-in could not be completed.");
          }
          return;
        }
      }

      const candidateToken = oauthToken || hashToken || storedToken;
      if (!candidateToken) {
        if (!cancelled) setStatus("signed_out");
        return;
      }

      try {
        const session = await fetchAuthSession(candidateToken);
        if (cancelled) return;
        applyValidatedSession(
          candidateToken,
          session.principal,
          session.homes,
          storedHome,
          oauthToken || hashToken ? true : fromLocal
        );
      } catch {
        if (cancelled) return;
        signOut();
      }
    }
    void bootstrap();
    return () => {
      cancelled = true;
    };
  }, [applyValidatedSession, signOut]);

  const activeHome = useMemo(
    () => homes.find((h) => h.home_id === activeHomeId) ?? null,
    [homes, activeHomeId]
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      accessToken,
      principal,
      homes,
      activeHomeId,
      activeHome,
      authError,
      signIn,
      signOut,
      setActiveHomeId,
      refreshSession,
      provisionHome,
    }),
    [
      status,
      accessToken,
      principal,
      homes,
      activeHomeId,
      activeHome,
      authError,
      signIn,
      signOut,
      setActiveHomeId,
      refreshSession,
      provisionHome,
    ]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside <AuthProvider>");
  }
  return ctx;
}
