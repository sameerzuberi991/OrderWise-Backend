"""Types used only inside the messaging module (Unaiza). TYPES layer.

InboundMessage, ChatMessage, ConversationState, ProductMatch. The shared
formats (Intent, Decision, SendResult) stay in app/contracts.py.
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
    """One message a retailer typed in the app's chat."""
    message_id: str      # the app's id for the message; a retried send carries the same one
    user_id: int         # the app login that sent it (users.id): the identity, not a phone number
    text: str
    ts: datetime         # when the server received it, UTC
    distributor_id: Optional[int] = None   # the distributor the chat is with; None = the house distributor


class ChatMessage(BaseModel):
    """A stored message in a shop's chat with a distributor, as the app shows it."""
    id: int
    client_id: Optional[str] = None   # the app's id, for messages the app sent
    direction: Literal["in", "out"]   # in = from the retailer, out = from the distributor's side
    text: str
    created_at: datetime
    distributor_id: Optional[int] = None   # the distributor the chat is with
    retailer_id: Optional[int] = None      # the shop the chat is with
    author_id: Optional[int] = None        # "out" typed by the distributor themselves; None = the assistant
    forwarded: bool = False                # forwarded from another chat


class Contact(BaseModel):
    """A distributor to chat with."""
    id: int        # the distributor's login (users.id)
    name: str
    phone: str


class Conversation(BaseModel):
    """One of a shop's chats: the distributor and the latest message."""
    distributor: Contact
    last_message: ChatMessage


class ShopContact(BaseModel):
    """A shop a distributor can chat with (it has an app login)."""
    retailer_id: int
    name: str
    phone: str
    area: str


class InboxEntry(ShopContact):
    """One shop in a distributor's chats, with the latest message."""
    last_message: ChatMessage


class PeerMessage(BaseModel):
    """A message between two distributors."""
    id: int
    client_id: Optional[str] = None
    sender_id: int
    recipient_id: int
    text: str
    created_at: datetime
    read_at: Optional[datetime] = None   # when the recipient opened it
    forwarded: bool = False


class PeerChat(BaseModel):
    """One of a distributor's chats with another distributor, with the latest message."""
    distributor: Contact
    last_message: PeerMessage


class AssistantMessage(BaseModel):
    """A message in a login's own chat with its assistant (notes and reminders)."""
    id: int
    client_id: Optional[str] = None
    direction: Literal["in", "out"]          # in = the user wrote it, out = the assistant
    text: str
    created_at: datetime
    forwarded: bool = False
    remind_at: Optional[datetime] = None     # a note that set a reminder: when it goes
    reminded_at: Optional[datetime] = None   # ... and when it went


class NoteReminder(BaseModel):
    """What the assistant made of a note that asks to be reminded."""
    at: Optional[datetime] = None   # None: the note gave no time we could read
    what: str


MessageKind = Literal["shop", "peer", "assistant"]   # the table: messages, direct_messages, assistant_messages


class ChatRef(BaseModel):
    """A chat as the person looking at it names it: their assistant, a shop (retailer
    id, for a distributor) or a distributor (login id, for a shop or another distributor)."""
    kind: Literal["assistant", "shop", "distributor"]
    id: Optional[int] = None   # None for the assistant


class MarkedMessage(BaseModel):
    """A message this login starred or pinned, with enough to show and open it."""
    kind: MessageKind
    message_id: int
    chat: ChatRef
    chat_name: str
    text: str
    created_at: datetime    # when the message was written
    mine: bool              # this login wrote it
    forwarded: bool = False
    starred_at: Optional[datetime] = None   # None = not starred
    pinned_at: Optional[datetime] = None    # None = not pinned


ASSISTANT_NAME = "My Assistant"   # each login's own chat for notes and reminders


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
    """One retailer's conversation, kept in Redis at conv:{user_id}."""
    stage: Stage = Stage.idle
    language: Optional[Language] = None
    pending_decision: Optional[Decision] = None
    last_inbound_at: Optional[datetime] = None  # the latest message; kept for analytics until G9 is settled
    pending_intent: Optional[Intent] = None     # awaiting_clarify: the order being worked out ...
    pending_ask: Optional[Ask] = None           # ... and the question it is waiting on
    offered: Optional[Intent] = None            # what the last reply priced: a "haan" next orders it
