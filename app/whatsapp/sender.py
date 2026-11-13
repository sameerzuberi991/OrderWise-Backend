"""`send_message` is the one way anything sends a WhatsApp message (replies,
Faizan's reminder job, offers).

FAKE FOR NOW: it logs the message and keeps it in `outbox` instead of calling
Meta. Replace the body with the Cloud API call, keep the signature.
"""
import logging
import uuid
from typing import Optional

from app.contracts import SendResult, Template
from app.identity import normalise_phone

log = logging.getLogger("orderwise.whatsapp")

# Everything "sent" while the sender is fake. Tests and the simulator read this.
outbox: list[dict] = []


def send_message(phone: str, text: Optional[str] = None, template: Optional[Template] = None) -> SendResult:
    """Send free text (inside the 24-hour window) or an approved template. Exactly one."""
    if (text is None) == (template is None):
        raise ValueError("send_message needs exactly one of text or template")

    to = normalise_phone(phone)
    message_id = f"fake-{uuid.uuid4()}"
    outbox.append({"id": message_id, "to": to, "text": text, "template": template.model_dump() if template else None})
    log.info("-> outbound to %s: %s", to, text if text is not None else f"template:{template.name}")
    return SendResult(ok=True, provider="fake", message_id=message_id)
