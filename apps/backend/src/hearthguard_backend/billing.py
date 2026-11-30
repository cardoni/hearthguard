"""Dual-mode SubscriptionGate and per-home entitlement management (ADR-004).

Isolates billing so HearthGuard works identically whether monetized via:
- Standalone flat per-home Stripe SKU (`standalone_stripe`, default $14.99/home/mo), or
- Ring Appstore billing (`ring_appstore`, isolated stub marked TODO(verify)).

Safety invariant: active incident acknowledgment and escalation stop controls are
NEVER blocked by billing status.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from hearthguard_core.clock import Clock, SystemClock
from hearthguard_core.db.models import HomeEntitlementRow, HomeRow
from hearthguard_core.db.session import DatabaseManager

BillingProvider = Literal["standalone_stripe", "ring_appstore", "beta_comp"]
PlanTier = Literal["trial", "family_home", "pro_agency"]
EntitlementStatus = Literal["ACTIVE", "TRIALING", "PAST_DUE", "CANCELED", "SUSPENDED"]

DEFAULT_TRIAL_DAYS = 14
PAST_DUE_SAFETY_GRACE_DAYS = 7


@dataclass(frozen=True)
class EntitlementDecision:
    """Result of checking whether a home is entitled to active camera monitoring."""

    allowed: bool
    home_id: str
    billing_provider: str
    plan_tier: str
    entitlement_status: str
    max_cameras: int
    monthly_price_cents: int
    reason: str


class SubscriptionGate(Protocol):
    """Dual-mode billing entitlement check interface (ADR-004)."""

    @property
    def provider_name(self) -> str: ...

    async def evaluate(
        self,
        entitlement: HomeEntitlementRow | None,
        *,
        home_id: str,
        requested_cameras: int = 0,
        now_ms: int,
    ) -> EntitlementDecision: ...


class StandaloneBillingGate:
    """External flat per-home billing (Stripe/direct) with safety grace on PAST_DUE."""

    @property
    def provider_name(self) -> str:
        return "standalone_stripe"

    async def evaluate(
        self,
        entitlement: HomeEntitlementRow | None,
        *,
        home_id: str,
        requested_cameras: int = 0,
        now_ms: int,
    ) -> EntitlementDecision:
        if entitlement is None:
            return EntitlementDecision(
                allowed=True,
                home_id=home_id,
                billing_provider="beta_comp",
                plan_tier="trial",
                entitlement_status="TRIALING",
                max_cameras=8,
                monthly_price_cents=1499,
                reason="implicit_staging_trial",
            )

        status = entitlement.entitlement_status
        if requested_cameras > entitlement.max_cameras:
            return EntitlementDecision(
                allowed=False,
                home_id=home_id,
                billing_provider=entitlement.billing_provider,
                plan_tier=entitlement.plan_tier,
                entitlement_status=status,
                max_cameras=entitlement.max_cameras,
                monthly_price_cents=entitlement.monthly_price_cents,
                reason=f"camera_limit_exceeded:{requested_cameras}>{entitlement.max_cameras}",
            )

        if status == "ACTIVE":
            return EntitlementDecision(
                allowed=True,
                home_id=home_id,
                billing_provider=entitlement.billing_provider,
                plan_tier=entitlement.plan_tier,
                entitlement_status=status,
                max_cameras=entitlement.max_cameras,
                monthly_price_cents=entitlement.monthly_price_cents,
                reason="active_subscription",
            )

        if status == "TRIALING":
            if entitlement.trial_ends_at_ms is not None and now_ms > entitlement.trial_ends_at_ms:
                return EntitlementDecision(
                    allowed=False,
                    home_id=home_id,
                    billing_provider=entitlement.billing_provider,
                    plan_tier=entitlement.plan_tier,
                    entitlement_status="EXPIRED_TRIAL",
                    max_cameras=entitlement.max_cameras,
                    monthly_price_cents=entitlement.monthly_price_cents,
                    reason="trial_expired",
                )
            return EntitlementDecision(
                allowed=True,
                home_id=home_id,
                billing_provider=entitlement.billing_provider,
                plan_tier=entitlement.plan_tier,
                entitlement_status=status,
                max_cameras=entitlement.max_cameras,
                monthly_price_cents=entitlement.monthly_price_cents,
                reason="active_trial",
            )

        if status == "PAST_DUE":
            grace_end = (
                entitlement.current_period_end_ms + PAST_DUE_SAFETY_GRACE_DAYS * 86_400_000
                if entitlement.current_period_end_ms is not None
                else None
            )
            if grace_end is None or now_ms <= grace_end:
                return EntitlementDecision(
                    allowed=True,
                    home_id=home_id,
                    billing_provider=entitlement.billing_provider,
                    plan_tier=entitlement.plan_tier,
                    entitlement_status=status,
                    max_cameras=entitlement.max_cameras,
                    monthly_price_cents=entitlement.monthly_price_cents,
                    reason="past_due_safety_grace",
                )
            return EntitlementDecision(
                allowed=False,
                home_id=home_id,
                billing_provider=entitlement.billing_provider,
                plan_tier=entitlement.plan_tier,
                entitlement_status=status,
                max_cameras=entitlement.max_cameras,
                monthly_price_cents=entitlement.monthly_price_cents,
                reason="past_due_grace_expired",
            )

        return EntitlementDecision(
            allowed=False,
            home_id=home_id,
            billing_provider=entitlement.billing_provider,
            plan_tier=entitlement.plan_tier,
            entitlement_status=status,
            max_cameras=entitlement.max_cameras,
            monthly_price_cents=entitlement.monthly_price_cents,
            reason=f"subscription_{status.lower()}",
        )


class RingAppstoreBillingGate:
    """Ring Appstore entitlement adapter (ADR-004).

    TODO(verify): Confirm exact Ring Appstore subscription entitlement webhook / API fields
    from Ring Developer Portal & `AmazonAppDev/ring-appstore-watchtower-sample` before enabling.
    """

    @property
    def provider_name(self) -> str:
        return "ring_appstore"

    async def evaluate(
        self,
        entitlement: HomeEntitlementRow | None,
        *,
        home_id: str,
        requested_cameras: int = 0,
        now_ms: int,
    ) -> EntitlementDecision:
        _ = now_ms
        if entitlement is None or entitlement.entitlement_status not in ("ACTIVE", "TRIALING"):
            status = entitlement.entitlement_status if entitlement is not None else "UNLINKED"
            return EntitlementDecision(
                allowed=False,
                home_id=home_id,
                billing_provider="ring_appstore",
                plan_tier=entitlement.plan_tier if entitlement is not None else "family_home",
                entitlement_status=status,
                max_cameras=entitlement.max_cameras if entitlement is not None else 8,
                monthly_price_cents=entitlement.monthly_price_cents
                if entitlement is not None
                else 1499,
                reason="ring_appstore_entitlement_inactive",
            )
        if requested_cameras > entitlement.max_cameras:
            return EntitlementDecision(
                allowed=False,
                home_id=home_id,
                billing_provider="ring_appstore",
                plan_tier=entitlement.plan_tier,
                entitlement_status=entitlement.entitlement_status,
                max_cameras=entitlement.max_cameras,
                monthly_price_cents=entitlement.monthly_price_cents,
                reason=f"camera_limit_exceeded:{requested_cameras}>{entitlement.max_cameras}",
            )
        return EntitlementDecision(
            allowed=True,
            home_id=home_id,
            billing_provider="ring_appstore",
            plan_tier=entitlement.plan_tier,
            entitlement_status=entitlement.entitlement_status,
            max_cameras=entitlement.max_cameras,
            monthly_price_cents=entitlement.monthly_price_cents,
            reason="ring_appstore_entitlement_active",
        )


class BillingEntitlementService:
    """Persists and evaluates per-home entitlements across billing providers."""

    def __init__(self, *, db: DatabaseManager, clock: Clock | None = None) -> None:
        self.db = db
        self.clock = clock or SystemClock()
        self._standalone_gate = StandaloneBillingGate()
        self._ring_gate = RingAppstoreBillingGate()

    def _gate_for(self, provider: str) -> SubscriptionGate:
        if provider == "ring_appstore":
            return self._ring_gate
        return self._standalone_gate

    async def upsert_entitlement(
        self,
        *,
        home_id: str,
        org_id: str = "family_default",
        billing_provider: BillingProvider = "standalone_stripe",
        plan_tier: PlanTier = "family_home",
        entitlement_status: EntitlementStatus = "ACTIVE",
        external_subscription_id: str | None = None,
        max_cameras: int = 8,
        monthly_price_cents: int = 1499,
        trial_ends_at_ms: int | None = None,
        current_period_end_ms: int | None = None,
    ) -> HomeEntitlementRow:
        now_ms = self.clock.now_ms()
        async with self.db.session() as session, session.begin():
            home = await session.get(HomeRow, home_id)
            if home is None:
                session.add(
                    HomeRow(
                        home_id=home_id,
                        org_id=org_id,
                        display_name=home_id,
                        created_at_ms=now_ms,
                        updated_at_ms=now_ms,
                    )
                )
            else:
                org_id = home.org_id

            row = await session.get(HomeEntitlementRow, home_id)
            if row is None:
                row = HomeEntitlementRow(
                    home_id=home_id,
                    org_id=org_id,
                    billing_provider=billing_provider,
                    plan_tier=plan_tier,
                    entitlement_status=entitlement_status,
                    external_subscription_id=external_subscription_id,
                    max_cameras=max_cameras,
                    monthly_price_cents=monthly_price_cents,
                    trial_ends_at_ms=trial_ends_at_ms,
                    current_period_end_ms=current_period_end_ms,
                    created_at_ms=now_ms,
                    updated_at_ms=now_ms,
                )
                session.add(row)
            else:
                row.billing_provider = billing_provider
                row.plan_tier = plan_tier
                row.entitlement_status = entitlement_status
                row.external_subscription_id = external_subscription_id
                row.max_cameras = max_cameras
                row.monthly_price_cents = monthly_price_cents
                row.trial_ends_at_ms = trial_ends_at_ms
                row.current_period_end_ms = current_period_end_ms
                row.updated_at_ms = now_ms
            return row

    async def check_home_entitlement(
        self,
        home_id: str,
        *,
        requested_cameras: int = 0,
    ) -> EntitlementDecision:
        now_ms = self.clock.now_ms()
        async with self.db.session() as session:
            row = await session.get(HomeEntitlementRow, home_id)
        provider = row.billing_provider if row is not None else "standalone_stripe"
        gate = self._gate_for(provider)
        return await gate.evaluate(
            row,
            home_id=home_id,
            requested_cameras=requested_cameras,
            now_ms=now_ms,
        )
