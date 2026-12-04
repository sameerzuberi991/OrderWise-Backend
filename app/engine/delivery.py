"""How a reorder reminder reaches the retailer: the only channel-specific part of
the reminder job. The engine plans the reminder and builds its message in both
forms (ReminderMessage); a channel delivers one of them.

    in-app chat  (now)    the whole text into the shop's chat, through the chat
                          agent's send_proactive (Unaiza), which also keeps the quote
                          waiting so the shop's "haan" places exactly that order
    WhatsApp     (later)  an approved template with the five placeholder values

The in-app chat replaced WhatsApp on 1 Dec 2026 because the Meta integration was
not connecting; WhatsApp is still the plan. Choose with REMINDER_CHANNEL=app|whatsapp.
"""
import logging
from collections.abc import Callable
from typing import Literal, Protocol

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.orm import Session

from app.contracts import SendResult
from app.engine.types import ReminderPlan
from app.models import Retailer

log = logging.getLogger("orderwise.engine.delivery")


class ReminderChannel(Protocol):
    name: str

    def deliver(self, db: Session, retailer: Retailer, plan: ReminderPlan) -> SendResult | None:
        """Send the reminder. None means it could not be addressed to this shop at all
        (for example, no app login): nothing was sent."""
        ...


class InAppChannel:
    """The OrderWise app's own chat (since 1 Dec 2026)."""
    name = "app"

    def __init__(self, send_proactive: Callable[..., SendResult | None] | None = None):
        self._send_proactive = send_proactive

    def deliver(self, db: Session, retailer: Retailer, plan: ReminderPlan) -> SendResult | None:
        send = self._send_proactive
        if send is None:
            # The chat agent's module (Unaiza). Imported here so the engine does not
            # depend on it at import time, and so tests can inject a fake instead.
            from app.messaging.outreach import send_proactive as send
        return send(db, retailer, plan.message.text, decision=plan.decision)


class WhatsAppTemplate(BaseModel):
    """An approved WhatsApp template and its placeholder values, in order."""
    name: str
    language: str
    params: list[str] = Field(default_factory=list)


TemplateSender = Callable[[str, WhatsAppTemplate], SendResult]


class WhatsAppChannel:
    """WhatsApp Business, for when the Meta integration is back. Outside the 24-hour
    reply window WhatsApp only allows approved templates, so the reminder goes as the
    template in app.engine.explain.REMINDER_TEMPLATE with its five placeholder values.
    The name and language must match what is approved on Meta; the text is Roman Urdu,
    so check whether Meta takes it under "ur" or needs "en"."""
    name = "whatsapp"
    TEMPLATE_NAME = "reorder_reminder"
    TEMPLATE_LANGUAGE = "ur"

    def __init__(self, send_template: TemplateSender | None = None):
        self._send_template = send_template

    def deliver(self, db: Session, retailer: Retailer, plan: ReminderPlan) -> SendResult | None:
        if self._send_template is None:
            raise RuntimeError("WhatsApp sending is not wired: the in-app chat is the channel since 1 Dec 2026. "
                               "Pass a template sender, or set REMINDER_CHANNEL=app.")
        template = WhatsAppTemplate(name=self.TEMPLATE_NAME, language=self.TEMPLATE_LANGUAGE,
                                    params=list(plan.message.params))
        return self._send_template(retailer.phone, template)


class DeliverySettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    reminder_channel: Literal["app", "whatsapp"] = "app"


def default_channel() -> ReminderChannel:
    """The channel REMINDER_CHANNEL names (default: the in-app chat)."""
    if DeliverySettings().reminder_channel == "whatsapp":
        return WhatsAppChannel()
    return InAppChannel()
