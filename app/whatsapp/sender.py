"""`send_message` is the one way anything sends a WhatsApp message (replies,
Faizan's reminder job, offers). DATA ACCESS layer (external API).

With WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID set, it calls Meta's Cloud API
(POST /{phone-number-id}/messages). Without them it is the stand-in: it logs the
message and keeps it in `outbox`, so development and tests need no Meta account.
In production, missing credentials are a failed SendResult, never a silent outbox.

A failed send never raises: the message has already been handled (an order may
be placed), so retrying the whole task would do it twice. The failure is logged
and returned.
"""
import logging
import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from typing import Iterator, Optional

import httpx

from app.config import Settings, get_settings
from app.contracts import SendResult, Template
from app.identity import normalise_phone

log = logging.getLogger("orderwise.whatsapp")

GRAPH_URL = "https://graph.facebook.com"

# Meta error codes worth a plain-language hint in the log.
HINTS = {
    131047: "more than 24 hours since the retailer's last message: send an approved template instead",
    132001: "the template does not exist in this language, or is not approved yet",
    132000: "the number of template parameters does not match the approved template",
    190: "the access token has expired or is invalid: create a new one",
    131030: "this number is not on the test number's allowed recipient list",
}

# Everything "sent" by the stand-in (no Meta credentials). Tests read this.
outbox: list[dict] = []

# Set while capture() is active: messages go here and nowhere else.
_captured: ContextVar[Optional[list[dict]]] = ContextVar("whatsapp_captured", default=None)


@contextmanager
def capture() -> Iterator[list[dict]]:
    """While active, send_message keeps each message in the yielded list instead of
    sending it, so /dev/simulate can show the replies and nothing reaches WhatsApp."""
    sent: list[dict] = []
    token = _captured.set(sent)
    try:
        yield sent
    finally:
        _captured.reset(token)


def send_message(phone: str, text: Optional[str] = None, template: Optional[Template] = None) -> SendResult:
    """Send free text (inside the 24-hour window) or an approved template. Exactly one."""
    if (text is None) == (template is None):
        raise ValueError("send_message needs exactly one of text or template")

    to = normalise_phone(phone)
    captured = _captured.get()
    if captured is not None:
        message_id = f"fake-{uuid.uuid4()}"
        captured.append(_record(message_id, to, text, template))
        return SendResult(ok=True, provider="fake", message_id=message_id)

    settings = get_settings()
    if settings.whatsapp_configured:
        return _send_via_meta(settings, to, text, template)
    if settings.env == "production":
        log.error("not sent to %s: WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID are not set", to)
        return SendResult(ok=False, provider="meta", error="WhatsApp credentials are not set")

    message_id = f"fake-{uuid.uuid4()}"
    outbox.append(_record(message_id, to, text, template))
    log.info("-> outbound to %s: %s", to, text if text is not None else f"template:{template.name}")
    return SendResult(ok=True, provider="fake", message_id=message_id)


def message_body(to: str, text: Optional[str] = None, template: Optional[Template] = None) -> dict:
    """The JSON Meta's /messages endpoint takes for one text or template message."""
    body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to}
    if text is not None:
        return body | {"type": "text", "text": {"preview_url": False, "body": text}}
    payload: dict = {"name": template.name, "language": {"code": template.language}}
    if template.params:
        # Meta rejects a parameter with a newline, a tab or more than four spaces in a row.
        payload["components"] = [{"type": "body", "parameters": [
            {"type": "text", "text": re.sub(r"\s+", " ", str(param)).strip()} for param in template.params]}]
    return body | {"type": "template", "template": payload}


@lru_cache
def get_http_client() -> httpx.Client:
    """One client for every send, so the connection to Meta is reused."""
    return httpx.Client(timeout=get_settings().whatsapp_send_timeout_seconds)


def _send_via_meta(settings: Settings, to: str, text: Optional[str], template: Optional[Template]) -> SendResult:
    url = f"{GRAPH_URL}/{settings.whatsapp_api_version}/{settings.whatsapp_phone_number_id}/messages"
    try:
        response = get_http_client().post(url, json=message_body(to, text, template),
                                          headers={"Authorization": f"Bearer {settings.whatsapp_token}"})
    except httpx.HTTPError as exc:
        error = f"{type(exc).__name__}: {exc}"
        log.warning("-> send to %s failed: %s", to, error)
        return SendResult(ok=False, provider="meta", error=error)

    data = _json(response)
    messages = data.get("messages") if isinstance(data, dict) else None
    if response.is_success and messages:
        message_id = messages[0].get("id")
        log.info("-> sent %s to %s (%s)", message_id, to, "text" if text is not None else f"template:{template.name}")
        return SendResult(ok=True, provider="meta", message_id=message_id)

    error = meta_error(response.status_code, data)
    log.warning("-> send to %s failed: %s", to, error)
    return SendResult(ok=False, provider="meta", error=error)


def meta_error(status: int, data) -> str:
    """Meta's error as "code: message (details)", with a hint for the common ones."""
    if not isinstance(data, dict) or not isinstance(data.get("error"), dict):
        return f"HTTP {status}"
    err = data["error"]
    code = err.get("code")
    text = f"{code}: {err.get('message') or err.get('type') or 'error'}"
    details = (err.get("error_data") or {}).get("details") if isinstance(err.get("error_data"), dict) else None
    if details:
        text += f" ({details})"
    if code in HINTS:
        text += f" [{HINTS[code]}]"
    return text


def _json(response: httpx.Response):
    try:
        return response.json()
    except ValueError:
        return None


def _record(message_id: str, to: str, text: Optional[str], template: Optional[Template]) -> dict:
    return {"id": message_id, "to": to, "text": text, "template": template.model_dump() if template else None}
