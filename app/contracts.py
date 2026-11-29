"""The shared formats the three modules exchange. Agreed as a team: change them
together, and mirror any change in OrderWise-Frontend/src/types.ts.

    WhatsApp/NLU (Unaiza) --Intent--> engine (Faizan) --Decision--> reply / dashboards
    engine + reconciliation (Sameer) --DecisionTrace--> decision_traces table
"""
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, model_validator

# Decimal inside Python (exact money maths), plain number in JSON.
Money = Annotated[Decimal, PlainSerializer(float, return_type=float, when_used="json")]
Quantity = Annotated[Decimal, PlainSerializer(float, return_type=float, when_used="json")]


# ---------------------------------------------------------------- Intent (Unaiza -> Faizan)
class IntentType(str, Enum):
    order = "order"
    reorder = "reorder"
    price_query = "price_query"
    negotiate = "negotiate"
    khata_query = "khata_query"
    greeting = "greeting"
    confirm = "confirm"   # "haan", "theek hai": accept the pending decision (decision G2)
    cancel = "cancel"     # "nahi": drop it
    other = "other"


class Language(str, Enum):
    en = "en"
    ur = "ur"              # Urdu script
    roman_ur = "roman_ur"  # Urdu in Latin letters
    mixed = "mixed"


class IntentItem(BaseModel):
    product_id: Optional[int] = None  # set once the product is resolved to a SKU
    query: Optional[str] = None       # the retailer's own words when it is not resolved
    qty: Optional[Quantity] = None
    unit: Optional[str] = None        # piece | dozen | peti | carton ...

    @model_validator(mode="after")
    def _needs_product_or_query(self):
        if self.product_id is None and not self.query:
            raise ValueError("an item needs product_id or query")
        return self


class Intent(BaseModel):
    type: IntentType
    items: list[IntentItem] = Field(default_factory=list)
    language: Language = Language.en
    raw_text: str


# ---------------------------------------------------------------- context passed to the engine
class RetailerContext(BaseModel):
    retailer_id: int
    phone: str
    name: str
    area: str
    segment: Optional[str] = None
    khata_balance: Optional[Money] = None  # positive = the retailer owes the distributor


# ---------------------------------------------------------------- Decision (Faizan -> everyone)
class DecisionAction(str, Enum):
    assist_order = "assist_order"
    suggest_discount = "suggest_discount"
    send_reminder = "send_reminder"
    negotiate = "negotiate"


class DecisionItem(BaseModel):
    """One priced line. Quantities are always pieces: the NLU converts cartons,
    petis and dozens with products.pack_size before the engine (decision G3)."""
    product_id: int
    name: str
    qty: Quantity
    unit_price: Money       # list price per piece, before offers (decision G7)
    net_unit_price: Money   # price per piece after offers, never below the floor; order_items stores this
    line_total: Money       # qty x net_unit_price


class AppliedOffer(BaseModel):
    offer_id: int
    name: str
    discount_amount: Money


class Decision(BaseModel):
    action: DecisionAction
    items: list[DecisionItem] = Field(default_factory=list)
    price: Money  # final total after offers
    applied_offers: list[AppliedOffer] = Field(default_factory=list)
    explanation: str
    trace_id: str


# ---------------------------------------------------------------- trace (engine + reconciliation)
class TraceKind(str, Enum):
    engine = "engine"
    reconciliation = "reconciliation"


class DecisionTrace(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: Optional[UUID] = None             # filled in when the trace is saved
    created_at: Optional[datetime] = None
    kind: TraceKind
    action: str                           # a DecisionAction, or a reconciliation result name
    retailer_id: Optional[int] = None
    inputs: dict[str, Any] = Field(default_factory=dict)       # what the decision was based on
    rules_fired: list[str] = Field(default_factory=list)       # which rules applied, in order
    outcome: dict[str, Any] = Field(default_factory=dict)      # what was decided (action, price ...)
    explanation: str = ""
    model: Optional[str] = None           # LLM that worded the explanation; null = template
    prompt_version: Optional[str] = None
    latency_ms: Optional[int] = None


# ---------------------------------------------------------------- send_message (Unaiza -> Faizan)
class Template(BaseModel):
    """A pre-approved WhatsApp template; needed outside the 24-hour reply window."""
    name: str
    language: str = "en"
    params: list[str] = Field(default_factory=list)


class SendResult(BaseModel):
    ok: bool
    provider: str  # fake | meta
    message_id: Optional[str] = None
    error: Optional[str] = None
