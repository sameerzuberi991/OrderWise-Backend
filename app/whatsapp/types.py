"""Types used only inside the WhatsApp module (Unaiza). TYPES layer.

InboundMessage, StatusUpdate, ConversationState, ProductMatch. The shared
formats (Intent, Decision, Template, SendResult) stay in app/contracts.py.
"""
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.contracts import Decision, Intent, Language

# The units an order line can name (decision G3). Converted to pieces before the engine.
UNITS = ("piece", "dozen", "peti", "carton")


class InboundMessage(BaseModel):
    """One message from a retailer, parsed from Meta's webhook."""
    wamid: str           # Meta's message id; the duplicate check uses it
    from_phone: str      # digits with the country code, e.g. 923001234567
    text: str            # empty unless kind is "text"
    ts: datetime         # when the retailer sent it, UTC
    kind: str = "text"   # Meta's message type: text, audio (voice notes), image, sticker ...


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


class Ask(BaseModel):
    """The one question the agent is waiting on for an order line (stage awaiting_clarify).
    The retailer answers with a number."""
    kind: Literal["which_product", "pack_size", "pieces", "cartons"]
    item_index: int                     # which line of the pending Intent it is about
    query: str                          # what the retailer typed for that line
    options: list[ProductMatch] = Field(default_factory=list)  # which_product: offered, numbered from 1
    product_name: Optional[str] = None  # pack_size / pieces / cartons: the matched product
    unit: Optional[str] = None          # pack_size / cartons: carton or peti
    pack_size: Optional[int] = None     # cartons: pieces per carton, stated in the question when known


class PlacedLine(BaseModel):
    """One confirmed line as it went into the order, next to what was quoted."""
    name: str
    quoted_qty: int                  # pieces in the quote
    quoted_price: Decimal            # net price per piece in the quote
    qty: int = 0                     # pieces ordered; 0 when the line was left out
    price: Optional[Decimal] = None  # price per piece charged; None when left out
    reason: Optional[str] = None     # why it was left out: "out of stock" | "no longer sold"


class PlacedOrder(BaseModel):
    order_id: Optional[int] = None   # None when nothing could be ordered
    total: Decimal = Decimal(0)
    lines: list[PlacedLine] = Field(default_factory=list)


class PriceFact(BaseModel):
    """A price the engine set, for a price question or haggling."""
    product: str
    per_piece: Decimal                       # net price per piece
    list_per_piece: Optional[Decimal] = None # set only when an offer lowers the list price
    pack_size: Optional[int] = None
    per_carton: Optional[Decimal] = None     # per_piece x pack_size
    pieces: Optional[int] = None             # when they asked about an amount ...
    total: Optional[Decimal] = None          # ... the engine's total for it


class ReplyFacts(BaseModel):
    """Everything a model-written reply may state. The guard rejects any number not given here."""
    shop: str
    khata_balance: Optional[Decimal] = None  # khata questions; positive = the shop owes the distributor
    prices: list[PriceFact] = Field(default_factory=list)


class Stage(str, Enum):
    idle = "idle"
    awaiting_confirm = "awaiting_confirm"   # a priced Decision waits for "haan" / "nahi" (G2)
    awaiting_clarify = "awaiting_clarify"   # we asked which product they meant
    menu = "menu"                           # the last reply offered *1* to repeat the last order


class SimulateDebug(BaseModel):
    """What the agent made of a simulated message (/dev/simulate)."""
    language: Optional[Language] = None
    stage: Stage = Stage.idle
    intent: Optional[Intent] = None       # the settled Intent, or the one waiting on a question
    ask: Optional[Ask] = None             # the question waiting for an answer, if any
    matches: dict[str, list[ProductMatch]] = Field(default_factory=dict)  # per product the retailer named
    decision: Optional[Decision] = None   # the quote waiting for "haan", if any


class SimulateResult(BaseModel):
    replies: list[str]
    debug: SimulateDebug


class ConversationState(BaseModel):
    """One retailer's conversation, kept in Redis at wa:conv:{phone}."""
    stage: Stage = Stage.idle
    language: Optional[Language] = None
    pending_decision: Optional[Decision] = None
    last_inbound_at: Optional[datetime] = None  # chooses free text or a template: the 24-hour window (G9)
    pending_intent: Optional[Intent] = None     # awaiting_clarify: the order being worked out ...
    pending_ask: Optional[Ask] = None           # ... and the question it is waiting on
