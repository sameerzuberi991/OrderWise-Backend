"""Types used only inside the WhatsApp module (Unaiza). TYPES layer.

InboundMessage, StatusUpdate, ConversationState, ProductMatch. The shared
formats (Intent, Decision, Template, SendResult) stay in app/contracts.py.
"""
from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel

from app.contracts import Decision, Language

# The units an order line can name (decision G3). Converted to pieces before the engine.
UNITS = ("piece", "dozen", "peti", "carton")


class InboundMessage(BaseModel):
    """One text message from a retailer, parsed from Meta's webhook."""
    wamid: str        # Meta's message id; the duplicate check uses it
    from_phone: str   # digits with the country code, e.g. 923001234567
    text: str
    ts: datetime      # when the retailer sent it, UTC


class StatusUpdate(BaseModel):
    """Meta reporting what happened to a message we sent."""
    wamid: str
    status: str                   # sent | delivered | read | failed
    recipient_phone: str
    ts: datetime
    error: Optional[str] = None   # "code: title" when the status is failed


class ProductMatch(BaseModel):
    """A product that matches what the retailer typed (decision G10)."""
    product_id: int
    name: str
    score: float  # cosine similarity of its closest name or alias; 1 = the same text


class Stage(str, Enum):
    idle = "idle"
    awaiting_confirm = "awaiting_confirm"   # a priced Decision waits for "haan" / "nahi" (G2)
    awaiting_clarify = "awaiting_clarify"   # we asked which product they meant
    menu = "menu"                           # the numbered-menu fallback is in charge


class ConversationState(BaseModel):
    """One retailer's conversation, kept in Redis at wa:conv:{phone}."""
    stage: Stage = Stage.idle
    language: Optional[Language] = None
    pending_decision: Optional[Decision] = None
    last_inbound_at: Optional[datetime] = None  # chooses free text or a template: the 24-hour window (G9)
