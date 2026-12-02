import type { NextRequest } from "next/server";

export function resolveBackendOrigin(): string {
  const raw =
    process.env.HEARTHGUARD_API_BASE_URL?.trim() ||
    process.env.NEXT_PUBLIC_API_BASE_URL?.trim() ||
    "http://localhost:8080";
  return raw.replace(/\/+$/, "");
}

export function resolvePublicWebOrigin(req: NextRequest): string {
  const forwardedHost = req.headers.get("x-forwarded-host")?.split(",")[0]?.trim();
  const forwardedProto = req.headers.get("x-forwarded-proto")?.split(",")[0]?.trim();
  if (forwardedHost && !forwardedHost.startsWith("0.0.0.0")) {
    const proto = forwardedProto === "http" || forwardedProto === "https" ? forwardedProto : "https";
    return `${proto}://${forwardedHost}`.replace(/\/+$/, "");
  }

  const host = req.headers.get("host")?.trim();
  if (host && !host.startsWith("0.0.0.0")) {
    const isLocal = host.startsWith("localhost") || host.startsWith("127.0.0.1");
    const proto = isLocal ? "http" : req.nextUrl.protocol.replace(/:$/, "") || "https";
    return `${proto}://${host}`.replace(/\/+$/, "");
  }

  const configured = process.env.NEXT_PUBLIC_APP_URL?.trim();
  if (configured) {
    return configured.replace(/\/+$/, "");
  }

  return req.nextUrl.origin.replace(/\/+$/, "");
}

export function sanitizeNextPath(raw: string | null | undefined): string {
  if (!raw) return "/dashboard";
  const candidate = raw.trim();
  if (!candidate.startsWith("/") || candidate.startsWith("//") || candidate.startsWith("/\\")) {
    return "/dashboard";
  }
  return candidate;
}

export function isSupportedProvider(raw: string): raw is "google" | "apple" {
  return raw === "google" || raw === "apple";
}
