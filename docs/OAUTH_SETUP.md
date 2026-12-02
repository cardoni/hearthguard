# Google & Apple Sign-In Setup Guide

HearthGuard uses standard OpenID Connect (OIDC) with cryptographic JWKS verification on the FastAPI backend (`apps/backend/src/hearthguard_backend/oauth_auth.py`) — **zero third-party auth vendor fees or MAU limits**.

Public self-signup is disabled by default (`HEARTHGUARD_OAUTH_ALLOW_SIGNUP=false`). Every verified Google or Apple sign-in is matched strictly against existing enabled rows in the `users` table (or `HEARTHGUARD_BOOTSTRAP_ADMIN_EMAILS`).

---

## Callback URLs to Register

Replace `<YOUR_WEB_DOMAIN>` with your deployed Next.js frontend domain (for example, `hearthguard.fly.dev` or your custom domain):

- **Google Authorized Redirect URI:**
  `https://<YOUR_WEB_DOMAIN>/api/auth/oauth/callback/google`
- **Apple Return URL (`form_post`):**
  `https://<YOUR_WEB_DOMAIN>/api/auth/oauth/callback/apple`

---

## 1. Google Sign-In (Free)

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create (or select) a project.
2. Go to **APIs & Services → OAuth consent screen**:
   - Choose **External** (or **Internal** if using Google Workspace).
   - Fill in App Name (`HearthGuard`), User Support Email, and Developer Contact Email.
   - Add scopes: `openid`, `email`, `profile`.
   - While in **Testing** mode, add your family's Google emails under **Test users** (or publish to Production when ready — `openid/email/profile` are non-sensitive scopes and require no Google verification!).
3. Go to **APIs & Services → Credentials → + Create Credentials → OAuth client ID**:
   - Application type: **Web application**
   - Authorized JavaScript origins: `https://<YOUR_WEB_DOMAIN>`
   - Authorized redirect URIs: `https://<YOUR_WEB_DOMAIN>/api/auth/oauth/callback/google`
4. Copy the generated **Client ID** and **Client Secret**.

---

## 2. Sign in with Apple (Requires Apple Developer Program)

> Note: Apple requires an active **Apple Developer Program** membership (\$99/year) to create a Services ID and domain-verified web Return URL, regardless of which auth library or service you use.

1. Open [Apple Developer Certificates, Identifiers & Profiles](https://developer.apple.com/account/resources/identifiers/list).
2. **Create an App ID** (if you don't already have one):
   - Register a new **App ID** (e.g., `com.yourdomain.hearthguard`) and enable the **Sign in with Apple** capability.
3. **Create a Services ID** (this is your `HEARTHGUARD_APPLE_CLIENT_ID`):
   - Register a new **Services ID** (e.g., `com.yourdomain.hearthguard.web`).
   - Enable **Sign in with Apple → Configure**:
     - Primary App ID: select the App ID from step 2.
     - Domains and Subdomains: `<YOUR_WEB_DOMAIN>`
     - Return URLs: `https://<YOUR_WEB_DOMAIN>/api/auth/oauth/callback/apple`
4. **Create a Sign in with Apple Private Key (`.p8`):**
   - Go to **Keys → +** → name it `HearthGuard Sign in with Apple` → check **Sign in with Apple → Configure** (select your Primary App ID).
   - Download the `.p8` file (shown once) and note the 10-character **Key ID** and your 10-character **Team ID** (top-right of the Apple Developer portal).
   - HearthGuard signs short-lived ES256 client-secret JWTs dynamically from this `.p8` key, so it **never expires every 6 months**.

---

## 3. Configure Secrets on Fly.io (Backend App Only)

All OAuth secrets live strictly on the **backend API** app (never committed to git, and never duplicated to the frontend web app):

```bash
# 1. Required for Google Sign-In
flyctl secrets set -a <your-backend-app> \
  HEARTHGUARD_GOOGLE_CLIENT_ID="your-client-id.apps.googleusercontent.com" \
  HEARTHGUARD_GOOGLE_CLIENT_SECRET="GOCSPX-..."

# 2. Required for Sign in with Apple (base64-encoding the .p8 avoids multiline shell issues)
APPLE_P8_B64=$(base64 -w0 AuthKey_XXXXXXXXXX.p8)
flyctl secrets set -a <your-backend-app> \
  HEARTHGUARD_APPLE_CLIENT_ID="com.yourdomain.hearthguard.web" \
  HEARTHGUARD_APPLE_TEAM_ID="YOURTEAMID" \
  HEARTHGUARD_APPLE_KEY_ID="YOURKEYID1" \
  HEARTHGUARD_APPLE_PRIVATE_KEY="$APPLE_P8_B64"

# 3. Session signing secret + your owner admin email(s)
flyctl secrets set -a <your-backend-app> \
  HEARTHGUARD_SESSION_SIGNING_SECRET="$(openssl rand -base64 32)" \
  HEARTHGUARD_BOOTSTRAP_ADMIN_EMAILS="you@example.com" \
  HEARTHGUARD_OAUTH_ALLOW_SIGNUP="false"
```

Once you sign in with your owner email, add your family members' Google or Apple emails directly inside HearthGuard under **Care & Rules → Family Access → Google & Apple Sign-In Accounts**.
