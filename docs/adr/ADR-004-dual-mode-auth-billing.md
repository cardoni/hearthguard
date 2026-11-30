# ADR-004: Dual-Mode OAuth Linking, Advisory-Locked Token Rotation & Billing Strategy

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

Ring supports both Ring-initiated linking (compatible with Ring Appstore billing) and Partner-initiated OAuth 2.0 PKCE S256 linking (which does not use Ring billing). Ring access tokens expire in ~4h and refresh tokens rotate on every refresh (~30-day TTL). Concurrent refreshes from multiple workers submit a spent refresh token and risk OAuth reuse revocation, blinding the home.

## Decision

1. Isolate account linking behind `AuthLinkingStrategy` supporting both **Partner-initiated PKCE S256** (staging & Stripe/external per-home billing if permitted) and **Ring-initiated passwordless linking** (Ring Appstore billing if mandated), paired with a `SubscriptionGate` interface.
2. Key users strictly by stable **Ring Account ID** (never email/name).
3. Centralize token refresh solely in the scheduler under a Postgres transaction advisory lock (`pg_advisory_xact_lock(hashtext('ring_token_refresh:' || account_id))`) with optimistic `token_version`, refreshing proactively at `expires_at - 30m`. Workers strictly read encrypted tokens (envelope encryption with `kid` for key rotation); on HTTP 401, workers re-read Postgres once before requesting a refresh. On `invalid_grant`, halt retries, mark account `NEEDS_REAUTH`, and alert family immediately.
4. Enforce POST-only signed ack links (GET renders confirmation view; only POST mutates state) so SMS/iMessage link previews cannot auto-acknowledge a fall.

## Consequences

- Zero refresh-token race lockouts across multiple backend/vision replicas.
- Billing model can adapt cleanly to Ring Partner Agreement terms verified in Phase 1/4 without touching core monitoring code.
