"""WhatsApp agent logic (Unaiza). SERVICE layer.

Understanding a message, resolving products and units, the confirm/cancel
dialogue and the reply text. Postgres goes through repository.py, Redis through
session.py and Meta through sender.py. No FastAPI, no SQL and no Redis calls here.
"""
import hashlib
import hmac
import logging
from datetime import datetime, timezone
from typing import Optional

from app.identity import normalise_phone
from app.whatsapp import session
from app.whatsapp.types import InboundMessage, StatusUpdate

log = logging.getLogger("orderwise.whatsapp")

SIGNATURE_PREFIX = "sha256="


def verify_signature(raw_body: bytes, header: str, app_secret: str) -> bool:
    """True when `header` (X-Hub-Signature-256, "sha256=<hex>") is the HMAC-SHA256 of
    the raw request body keyed with the Meta app secret. Always False without a
    secret, because anyone can compute an HMAC with an empty key."""
    if not app_secret or not header.startswith(SIGNATURE_PREFIX):
        return False
    expected = hmac.new(app_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header[len(SIGNATURE_PREFIX):].encode())


def verify_subscription(mode: Optional[str], token: Optional[str], verify_token: str) -> bool:
    """Meta's GET handshake: accept only hub.mode=subscribe carrying our verify token."""
    if not verify_token or mode != "subscribe" or token is None:
        return False
    return hmac.compare_digest(token.encode(), verify_token.encode())


# ---------------------------------------------------------------- inbound webhook
def parse_inbound(payload: dict) -> list[InboundMessage | StatusUpdate]:
    """Meta's webhook payload -> its text messages and status updates, in order.
    Leaves out echoes of our own number, other webhook fields (such as
    smb_message_echoes) and anything that is not a text message. Pure: no Redis."""
    found: list[InboundMessage | StatusUpdate] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue
            value = change.get("value") or {}
            our_number = normalise_phone((value.get("metadata") or {}).get("display_phone_number", ""))
            for raw in value.get("messages") or []:
                if message := _inbound_message(raw, our_number):
                    found.append(message)
            for raw in value.get("statuses") or []:
                if status := _status_update(raw):
                    found.append(status)
    return found


def accept_webhook(payload: dict) -> list[InboundMessage]:
    """Runs inside the webhook request: logs the status updates and returns the
    messages not received before (Meta retries deliveries), ready to queue."""
    new: list[InboundMessage] = []
    for item in parse_inbound(payload):
        if isinstance(item, StatusUpdate):
            _log_status(item)
        elif session.mark_seen(item.wamid):
            new.append(item)
        else:
            log.info("skipped %s: already received", item.wamid)
    return new


def _inbound_message(raw: dict, our_number: str) -> Optional[InboundMessage]:
    sender = normalise_phone(raw.get("from", ""))
    if not sender or sender == our_number:
        return None  # an echo of a message we sent
    if raw.get("type") != "text":
        log.info("ignored a %s message from %s: only text is handled", raw.get("type"), sender)
        return None
    text = ((raw.get("text") or {}).get("body") or "").strip()
    if not raw.get("id") or not text:
        return None
    return InboundMessage(wamid=raw["id"], from_phone=sender, text=text, ts=_timestamp(raw.get("timestamp")))


def _status_update(raw: dict) -> Optional[StatusUpdate]:
    if not raw.get("id") or not raw.get("status"):
        return None
    error = None
    if raw.get("errors"):
        first = raw["errors"][0]
        error = f"{first.get('code')}: {first.get('title') or first.get('message')}"
    return StatusUpdate(wamid=raw["id"], status=raw["status"],
                        recipient_phone=normalise_phone(raw.get("recipient_id", "")),
                        ts=_timestamp(raw.get("timestamp")), error=error)


def _timestamp(value) -> datetime:
    """Meta sends Unix seconds as a string. A missing or unreadable one becomes now."""
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return datetime.now(timezone.utc)


def _log_status(status: StatusUpdate) -> None:
    if status.status == "failed":
        log.warning("message %s to %s failed: %s", status.wamid, status.recipient_phone, status.error)
    else:
        log.info("message %s to %s: %s", status.wamid, status.recipient_phone, status.status)
