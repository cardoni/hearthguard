import { type NextRequest, NextResponse } from "next/server";
import {
  isSupportedProvider,
  resolveBackendOrigin,
  resolvePublicWebOrigin,
  sanitizeNextPath,
} from "../../_shared";

async function processCallback(
  req: NextRequest,
  providerRaw: string,
  params: {
    code: string;
    state: string;
    error: string;
    errorDescription: string;
    userJson?: string | null;
  }
): Promise<NextResponse> {
  const origin = resolvePublicWebOrigin(req);

  if (!isSupportedProvider(providerRaw)) {
    return NextResponse.redirect(
      `${origin}/dashboard?auth_error=${encodeURIComponent("Unsupported sign-in provider.")}`,
      303
    );
  }

  if (params.error) {
    const friendly =
      params.error === "user_cancelled_authorize" || params.error === "access_denied"
        ? "Sign-in was cancelled."
        : params.errorDescription || `Sign-in failed (${params.error}).`;
    return NextResponse.redirect(
      `${origin}/dashboard?auth_error=${encodeURIComponent(friendly)}`,
      303
    );
  }

  if (!params.code || !params.state) {
    return NextResponse.redirect(
      `${origin}/dashboard?auth_error=${encodeURIComponent("Incomplete sign-in response from provider.")}`,
      303
    );
  }

  const redirectUri = `${origin}/api/auth/oauth/callback/${providerRaw}`;
  const targetUrl = `${resolveBackendOrigin()}/v1/auth/oauth/${providerRaw}/callback`;

  try {
    const upstream = await fetch(targetUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({
        code: params.code,
        state: params.state,
        redirect_uri: redirectUri,
        user_json: params.userJson ?? null,
      }),
      cache: "no-store",
    });

    const data = (await upstream.json().catch(() => ({}))) as {
      handoff_code?: string;
      next_path?: string;
      detail?: string;
    };

    const destPath = sanitizeNextPath(data.next_path);
    if (!upstream.ok || !data.handoff_code) {
      const msg = data.detail || "Unable to verify your account.";
      return NextResponse.redirect(
        `${origin}${destPath}?auth_error=${encodeURIComponent(msg)}`,
        303
      );
    }

    const sep = destPath.includes("?") ? "&" : "?";
    return NextResponse.redirect(
      `${origin}${destPath}${sep}oauth_code=${encodeURIComponent(data.handoff_code)}`,
      303
    );
  } catch {
    return NextResponse.redirect(
      `${origin}/dashboard?auth_error=${encodeURIComponent("Unable to reach HearthGuard authentication service.")}`,
      303
    );
  }
}

export async function GET(
  req: NextRequest,
  context: { params: Promise<{ provider: string }> }
): Promise<NextResponse> {
  const { provider } = await context.params;
  const sp = req.nextUrl.searchParams;
  return processCallback(req, provider, {
    code: sp.get("code") || "",
    state: sp.get("state") || "",
    error: sp.get("error") || "",
    errorDescription: sp.get("error_description") || "",
  });
}

export async function POST(
  req: NextRequest,
  context: { params: Promise<{ provider: string }> }
): Promise<NextResponse> {
  const { provider } = await context.params;
  // Apple Sign-In sends authorization code via `response_mode=form_post`
  const form = await req.formData();
  const str = (key: string) => {
    const val = form.get(key);
    return typeof val === "string" ? val : "";
  };
  return processCallback(req, provider, {
    code: str("code"),
    state: str("state"),
    error: str("error"),
    errorDescription: str("error_description"),
    userJson: str("user") || null,
  });
}
