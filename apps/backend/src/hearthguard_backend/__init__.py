"""HearthGuard FastAPI backend: webhooks, OAuth, token refresher, incidents, rules, visits, digest."""

from hearthguard_backend.ack_tokens import AckTokenClaims, AckTokenError, AckTokenSigner
from hearthguard_backend.app import create_app
from hearthguard_backend.billing import (
    BillingEntitlementService,
    BillingProvider,
    EntitlementDecision,
    EntitlementStatus,
    PlanTier,
    RingAppstoreBillingGate,
    StandaloneBillingGate,
    SubscriptionGate,
)
from hearthguard_backend.certify_preflight import (
    CertifyPreflightReport,
    PreflightCheckItem,
    evaluate_certify_preflight,
)
from hearthguard_backend.cost_telemetry import (
    CostTelemetryService,
    HomeCostReport,
    UnitCostModel,
    current_billing_month_utc,
)
from hearthguard_backend.deadman import DeadManWatchdog, WatchdogStatus
from hearthguard_backend.debug_overlay import DebugCameraFrame, DebugFrameHub
from hearthguard_backend.digest import DailyDigestService
from hearthguard_backend.incidents import AckAction, IncidentEscalationService, IncidentView
from hearthguard_backend.notifiers import (
    ContactTarget,
    DeliveryResult,
    FakeNotificationDispatcher,
    NotificationDispatcher,
    RecordedNotification,
    TwilioRestDispatcher,
    render_dtmf_response_twiml,
    render_escalation_twiml,
    verify_twilio_signature,
)
from hearthguard_backend.scheduler_rules import RoutineRuleEngine, is_time_in_window
from hearthguard_backend.tenant_auth import (
    IssuedTenantToken,
    TenantPrincipal,
    TenantRole,
    TenantTokenService,
    hash_tenant_token,
)
from hearthguard_backend.token_refresher import (
    DecryptedTokenState,
    RefreshOutcome,
    RefreshStatus,
    RingTokenRefresher,
)
from hearthguard_backend.visits import CaregiverVisitService, ScheduleAlertCandidate

__all__ = [
    "AckAction",
    "AckTokenClaims",
    "AckTokenError",
    "AckTokenSigner",
    "BillingEntitlementService",
    "BillingProvider",
    "CaregiverVisitService",
    "CertifyPreflightReport",
    "ContactTarget",
    "CostTelemetryService",
    "DailyDigestService",
    "DeadManWatchdog",
    "DebugCameraFrame",
    "DebugFrameHub",
    "DecryptedTokenState",
    "DeliveryResult",
    "EntitlementDecision",
    "EntitlementStatus",
    "FakeNotificationDispatcher",
    "HomeCostReport",
    "IncidentEscalationService",
    "IncidentView",
    "IssuedTenantToken",
    "NotificationDispatcher",
    "PlanTier",
    "PreflightCheckItem",
    "RecordedNotification",
    "RefreshOutcome",
    "RefreshStatus",
    "RingAppstoreBillingGate",
    "RingTokenRefresher",
    "RoutineRuleEngine",
    "ScheduleAlertCandidate",
    "StandaloneBillingGate",
    "SubscriptionGate",
    "TenantPrincipal",
    "TenantRole",
    "TenantTokenService",
    "TwilioRestDispatcher",
    "UnitCostModel",
    "WatchdogStatus",
    "create_app",
    "current_billing_month_utc",
    "evaluate_certify_preflight",
    "hash_tenant_token",
    "is_time_in_window",
    "render_dtmf_response_twiml",
    "render_escalation_twiml",
    "verify_twilio_signature",
]
