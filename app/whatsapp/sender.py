"""`send_message` is the one way anything sends a WhatsApp message (replies,
Faizan's reminder job, offers).

FAKE FOR NOW: it logs the message and keeps it in `outbox` instead of calling
Meta. Replace the body with the Cloud API call, keep the signature.
"""
import logging
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, Optional

from app.contracts import SendResult, Template
from app.identity import normalise_phone

log = logging.getLogger("orderwise.whatsapp")

# Everything "sent" while the sender is fake. Tests read this.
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
    message_id = f"fake-{uuid.uuid4()}"
    message = {"id": message_id, "to": to, "text": text, "template": template.model_dump() if template else None}
    captured = _captured.get()
    if captured is not None:
        captured.append(message)
        return SendResult(ok=True, provider="fake", message_id=message_id)
    outbox.append(message)
    log.info("-> outbound to %s: %s", to, text if text is not None else f"template:{template.name}")
    return SendResult(ok=True, provider="fake", message_id=message_id)
