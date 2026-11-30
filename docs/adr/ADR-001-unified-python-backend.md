# ADR-001: Unified Python 3.12 Backend + Postgres Queue

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

The initial draft considered splitting webhook ingestion and the Ring client into TypeScript (Cloudflare Worker + Cloudflare Queues) while running the computer-vision worker in Python 3.12.

## Decision

Standardize the entire backend (`apps/backend`, `apps/vision`, `packages/core`, `packages/ring_client`) on **Python 3.12** managed via `uv` workspaces with `mypy --strict`, `ruff`, Pydantic v2, and async SQLAlchemy 2.0.

Use **Postgres** as both the system of record and durable job queue (`INSERT ... ON CONFLICT (request_id) DO NOTHING`, `FOR UPDATE SKIP LOCKED`, `LISTEN/NOTIFY`). Keep **Next.js (TypeScript)** strictly for `/apps/web` PWA consuming OpenAPI schemas generated from FastAPI.

Deploy as two cloud containers on Fly.io (`hearthguard-backend` and `hearthguard-vision`) backed by managed Postgres (~$10-15/month base infra), keeping the webhook ingest module logically isolated on its own small DB pool with a hard `<1.5s` timeout so Ring's `<5s` HTTP 200 SLA is never impacted by vision backpressure.

## Consequences

- Single Ring Partner API client, single HMAC/crypto implementation, zero cross-language schema drift.
- Atomic webhook deduplication + queueing in a single Postgres transaction.
- Sub-10ms local dispatch with straightforward horizontal scaling up to hundreds of homes; `/webhooks/ring` can be split into an independent deployable later without touching business logic.
- Dead-man watchdog must remain **external** to the Fly.io host (e.g., Healthchecks.io or an independent Cloudflare Worker cron) so a VM/region outage still pages the operator.
