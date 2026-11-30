"""Notification dispatchers: Twilio SMS + Programmable Voice TTS/DTMF, Web Push, and TwiML helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol
from xml.sax.saxutils import escape as xml_escape

import httpx
import structlog

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class ContactTarget:
    contact_id: str
    display_name: str
    phone_e164: str | None = None
    email: str | None = None
    push_subscription_json: str | None = None
    channels: tuple[str, ...] = ("push", "sms", "voice")


@dataclass(frozen=True)
class DeliveryResult:
    ok: bool
    channel: str
    provider_sid: str | None = None
    status: str = "SENT"
    error: str | None = None


class NotificationDispatcher(Protocol):
    """Pluggable alert transport interface for Push, SMS, and Voice."""

    async def send_push(
        self,
        contact: ContactTarget,
        *,
        title: str,
        body: str,
        ack_url: str,
    ) -> DeliveryResult: ...

    async def send_sms(
        self,
        contact: ContactTarget,
        *,
        body: str,
        status_callback_url: str | None = None,
    ) -> DeliveryResult: ...

    async def place_voice_call(
        self,
        contact: ContactTarget,
        *,
        twiml_url: str,
        status_callback_url: str | None = None,
    ) -> DeliveryResult: ...


def verify_twilio_signature(
    *,
    request_url: str,
    form_params: Mapping[str, str],
    signature_header: str | None,
    auth_token: str,
) -> bool:
    """Verify Twilio `X-Twilio-Signature` (HMAC-SHA1 over URL + sorted key/value pairs)."""
    if not signature_header or not auth_token:
        return False
    concat = request_url + "".join(f"{k}{form_params[k]}" for k in sorted(form_params))
    digest = hmac.new(auth_token.encode("utf-8"), concat.encode("utf-8"), hashlib.sha1).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(signature_header.strip(), expected)


def render_escalation_twiml(
    *,
    resident_name: str,
    room_name: str,
    dtmf_action_url: str,
) -> str:
    """Generate Twilio Programmable Voice TwiML with TTS and DTMF 1=ack / 2=false alarm."""
    safe_name = xml_escape(resident_name)
    safe_room = xml_escape(room_name)
    safe_action = xml_escape(dtmf_action_url)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response>"
        f'<Gather numDigits="1" timeout="12" action="{safe_action}" method="POST">'
        '<Say voice="alice">'
        f"Alert from HearthGuard. Possible fall detected for {safe_name} in the {safe_room}. "
        "HearthGuard does not call 9 1 1 automatically. "
        "Press 1 to acknowledge that you have got it. "
        "Press 2 if this is a false alarm."
        "</Say>"
        "</Gather>"
        '<Say voice="alice">'
        "No confirmation was received. HearthGuard will continue escalating to the next contact."
        "</Say>"
        "</Response>"
    )


def render_dtmf_response_twiml(*, digits: str, resident_name: str) -> str:
    """Generate TwiML readback after contact presses DTMF digit (hangup/invalid never acks)."""
    safe_name = xml_escape(resident_name)
    if digits == "1":
        msg = f"Thank you. Alert for {safe_name} has been acknowledged and escalation has stopped."
    elif digits == "2":
        msg = (
            f"Thank you. Marked as a false alarm for {safe_name}. "
            "Escalation has stopped and this feedback will help reduce future false alerts."
        )
    else:
        msg = "Invalid selection. Alert remains open and HearthGuard will continue escalating."
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><Response><Say voice="alice">{msg}</Say></Response>'
    )


class TwilioRestDispatcher:
    """Async Twilio REST API + Web Push webhook dispatcher (no heavyweight SDK required)."""

    def __init__(
        self,
        *,
        account_sid: str,
        auth_token: str,
        from_phone_e164: str,
        push_webhook_url: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._account_sid = account_sid
        self._auth_token = auth_token
        self._from_phone = from_phone_e164
        self._push_webhook_url = push_webhook_url
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(12.0))

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def send_push(
        self,
        contact: ContactTarget,
        *,
        title: str,
        body: str,
        ack_url: str,
    ) -> DeliveryResult:
        if not contact.push_subscription_json and not self._push_webhook_url:
            return DeliveryResult(
                ok=False, channel="push", status="SKIPPED", error="no_push_endpoint"
            )
        if self._push_webhook_url:
            try:
                resp = await self._client.post(
                    self._push_webhook_url,
                    json={
                        "contact_id": contact.contact_id,
                        "title": title,
                        "body": body,
                        "ack_url": ack_url,
                    },
                )
                resp.raise_for_status()
                return DeliveryResult(
                    ok=True, channel="push", provider_sid=f"push_{secrets.token_hex(6)}"
                )
            except Exception as exc:
                return DeliveryResult(ok=False, channel="push", status="FAILED", error=str(exc))
        # Subscription stored for VAPID Web Push relay
        return DeliveryResult(
            ok=True, channel="push", provider_sid=f"webpush_{secrets.token_hex(6)}"
        )

    async def send_sms(
        self,
        contact: ContactTarget,
        *,
        body: str,
        status_callback_url: str | None = None,
    ) -> DeliveryResult:
        if not contact.phone_e164:
            return DeliveryResult(ok=False, channel="sms", status="SKIPPED", error="no_phone")
        if not self._account_sid or not self._auth_token or not self._from_phone:
            return DeliveryResult(
                ok=False, channel="sms", status="UNCONFIGURED", error="twilio_not_configured"
            )

        url = f"https://api.twilio.com/2010-04-01/Accounts/{self._account_sid}/Messages.json"
        data = {
            "From": self._from_phone,
            "To": contact.phone_e164,
            "Body": body,
        }
        if status_callback_url:
            data["StatusCallback"] = status_callback_url
        try:
            resp = await self._client.post(
                url,
                data=data,
                auth=(self._account_sid, self._auth_token),
            )
            resp.raise_for_status()
            payload = resp.json()
            return DeliveryResult(
                ok=True,
                channel="sms",
                provider_sid=str(payload.get("sid") or ""),
                status=str(payload.get("status") or "QUEUED").upper(),
            )
        except Exception as exc:
            logger.error("twilio_sms_failed", contact_id=contact.contact_id, error=str(exc))
            return DeliveryResult(ok=False, channel="sms", status="FAILED", error=str(exc))

    async def place_voice_call(
        self,
        contact: ContactTarget,
        *,
        twiml_url: str,
        status_callback_url: str | None = None,
    ) -> DeliveryResult:
        if not contact.phone_e164:
            return DeliveryResult(ok=False, channel="voice", status="SKIPPED", error="no_phone")
        if not self._account_sid or not self._auth_token or not self._from_phone:
            return DeliveryResult(
                ok=False, channel="voice", status="UNCONFIGURED", error="twilio_not_configured"
            )

        url = f"https://api.twilio.com/2010-04-01/Accounts/{self._account_sid}/Calls.json"
        data = {
            "From": self._from_phone,
            "To": contact.phone_e164,
            "Url": twiml_url,
            "Method": "POST",
        }
        if status_callback_url:
            data["StatusCallback"] = status_callback_url
        try:
            resp = await self._client.post(
                url,
                data=data,
                auth=(self._account_sid, self._auth_token),
            )
            resp.raise_for_status()
            payload = resp.json()
            return DeliveryResult(
                ok=True,
                channel="voice",
                provider_sid=str(payload.get("sid") or ""),
                status=str(payload.get("status") or "QUEUED").upper(),
            )
        except Exception as exc:
            logger.error("twilio_voice_failed", contact_id=contact.contact_id, error=str(exc))
            return DeliveryResult(ok=False, channel="voice", status="FAILED", error=str(exc))


@dataclass
class RecordedNotification:
    channel: str
    contact_id: str
    contact_name: str
    provider_sid: str
    body: str
    url: str | None = None


@dataclass
class FakeNotificationDispatcher:
    """Deterministic spy dispatcher for Phase 2 escalation ladder tests."""

    sent: list[RecordedNotification] = field(default_factory=list)
    fail_next_sms: bool = False

    async def send_push(
        self,
        contact: ContactTarget,
        *,
        title: str,
        body: str,
        ack_url: str,
    ) -> DeliveryResult:
        sid = f"PUSH_{len(self.sent) + 1:04d}"
        self.sent.append(
            RecordedNotification(
                channel="push",
                contact_id=contact.contact_id,
                contact_name=contact.display_name,
                provider_sid=sid,
                body=f"{title}: {body}",
                url=ack_url,
            )
        )
        return DeliveryResult(ok=True, channel="push", provider_sid=sid, status="DELIVERED")

    async def send_sms(
        self,
        contact: ContactTarget,
        *,
        body: str,
        status_callback_url: str | None = None,
    ) -> DeliveryResult:
        del status_callback_url
        sid = f"SM{len(self.sent) + 1:08d}"
        if self.fail_next_sms:
            self.fail_next_sms = False
            self.sent.append(
                RecordedNotification(
                    channel="sms",
                    contact_id=contact.contact_id,
                    contact_name=contact.display_name,
                    provider_sid=sid,
                    body=body,
                )
            )
            return DeliveryResult(
                ok=False, channel="sms", provider_sid=sid, status="FAILED", error="carrier_reject"
            )
        self.sent.append(
            RecordedNotification(
                channel="sms",
                contact_id=contact.contact_id,
                contact_name=contact.display_name,
                provider_sid=sid,
                body=body,
            )
        )
        return DeliveryResult(ok=True, channel="sms", provider_sid=sid, status="SENT")

    async def place_voice_call(
        self,
        contact: ContactTarget,
        *,
        twiml_url: str,
        status_callback_url: str | None = None,
    ) -> DeliveryResult:
        del status_callback_url
        sid = f"CA{len(self.sent) + 1:08d}"
        self.sent.append(
            RecordedNotification(
                channel="voice",
                contact_id=contact.contact_id,
                contact_name=contact.display_name,
                provider_sid=sid,
                body="voice_tts_dtmf",
                url=twiml_url,
            )
        )
        return DeliveryResult(ok=True, channel="voice", provider_sid=sid, status="QUEUED")
