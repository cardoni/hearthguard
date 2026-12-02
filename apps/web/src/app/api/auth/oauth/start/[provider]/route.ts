import { type NextRequest, NextResponse } from "next/server";
import {
  isSupportedProvider,
  resolveBackendOrigin,
  resolvePublicWebOrigin,
  sanitizeNextPath,
} from "../../_shared";

export async function GET(
  req: NextRequest,
  context: { params: Promise<{ provider: string }> }
): Promise<NextResponse> {
  const { provider } = await context.params;
  const origin = resolvePublicWebOrigin(req);
  const nextPath = sanitizeNextPath(req.nextUrl.searchParams.get("next"));

  if (!isSupportedProvider(provider)) {
    return NextResponse.redirect(
      `${origin}${nextPath}?auth_error=${encodeURIComponent("Unsupported sign-in provider.")}`,
      302
    );
  }

  const redirectUri = `${origin}/api/auth/oauth/callback/${provider}`;
  const targetUrl = `${resolveBackendOrigin()}/v1/auth/oauth/${provider}/start`;

  try {
    const upstream = await fetch(targetUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ redirect_uri: redirectUri, next_path: nextPath }),
      cache: "no-store",
    });

    const data = (await upstream.json().catch(() => ({}))) as {
      authorization_url?: string;
      detail?: string;
    };

    if (!upstream.ok || !data.authorization_url) {
      const msg =
        data.detail ||
        `${provider === "google" ? "Google" : "Apple"} Sign-In is not configured yet.`;
      return NextResponse.redirect(
        `${origin}${nextPath}?auth_error=${encodeURIComponent(msg)}`,
        302
      );
    }

    return NextResponse.redirect(data.authorization_url, 302);
  } catch {
    return NextResponse.redirect(
      `${origin}${nextPath}?auth_error=${encodeURIComponent("Unable to start sign-in. Please try again.")}`,
      302
    );
  }
}
