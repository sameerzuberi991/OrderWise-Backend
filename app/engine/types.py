"""The engine's internal data, as immutable dataclasses.

These never cross a module boundary: the store builds them from database rows,
the pure pricing functions pass them around, and the Engine turns the result
into the shared Pydantic `Decision` from `app.contracts`. They carry no
validation beyond a few invariants, because only our own code creates them.
"""
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from app.contracts import Decision
from app.engine import rules
from app.engine.money import ZERO, to_money

DiscountType = Literal["percent", "flat"]


@dataclass(frozen=True, slots=True)
class ProductFacts:
    id: int
    name: str
    category: str | None
    list_price: Decimal        # per piece
    floor: Decimal | None      # never sell below; None = no offer may apply
    stock: int
    active: bool
    expiry_date: date | None = None  # due date; past it the product is never sold


@dataclass(frozen=True, slots=True)
class OfferFacts:
    id: int
    name: str
    product_id: int | None     # set: this product only
    category: str | None       # product_id unset: this category; both unset: everything
    discount_type: DiscountType
    discount_value: Decimal    # percent of list price, or rupees off per piece
    min_qty: int               # pieces, per line
    segment: str | None        # None = every retailer
    starts_at: datetime
    ends_at: datetime | None   # None = no end date
    stackable: bool
    active: bool

    def __post_init__(self) -> None:
        if self.discount_value <= 0:
            raise ValueError(f"offer {self.id}: discount_value must be positive")
        if self.discount_type == "percent" and self.discount_value > 100:
            raise ValueError(f"offer {self.id}: a percent discount cannot exceed 100")
        if self.min_qty < 1:
            raise ValueError(f"offer {self.id}: min_qty must be at least 1")
        if self.starts_at.tzinfo is None or (self.ends_at is not None and self.ends_at.tzinfo is None):
            raise ValueError(f"offer {self.id}: dates must be timezone-aware")


@dataclass(frozen=True, slots=True)
class PricingContext:
    segment: str | None
    now: datetime

    def __post_init__(self) -> None:
        if self.now.tzinfo is None:
            raise ValueError("PricingContext.now must be timezone-aware")


@dataclass(frozen=True, slots=True)
class LineInput:
    product_id: int
    qty: int                   # pieces

    def __post_init__(self) -> None:
        if self.qty <= 0:
            raise ValueError(f"quantity must be positive, got {self.qty}")


@dataclass(frozen=True, slots=True)
class OfferApplication:
    offer_id: int
    name: str
    discount_per_piece: Decimal  # what this offer actually took off, after the floor
    qty: int
    min_qty: int = 1             # the offer's conditions, so the explanation can say why it applied
    segment: str | None = None

    @property
    def amount(self) -> Decimal:
        return to_money(self.discount_per_piece * self.qty)


@dataclass(frozen=True, slots=True)
class NearMiss:
    """An offer for this product or its category that did not apply, and why."""
    offer_id: int
    name: str
    reason: rules.OfferSkip
    min_qty: int
    saving_per_piece: Decimal = ZERO  # what it would take off one piece if it applied, within the floor


@dataclass(frozen=True, slots=True)
class PricedLine:
    product: ProductFacts
    qty: int
    net_price: Decimal           # per piece, after offers; never below the floor
    offers: tuple[OfferApplication, ...] = ()
    floor_clamped: bool = False
    near_misses: tuple[NearMiss, ...] = ()

    @property
    def list_price(self) -> Decimal:
        return self.product.list_price

    @property
    def line_total(self) -> Decimal:
        return to_money(self.net_price * self.qty)

    @property
    def discount_total(self) -> Decimal:
        return to_money((self.list_price - self.net_price) * self.qty)


@dataclass(frozen=True, slots=True)
class SkippedLine:
    product_id: int
    qty: int
    reason: rules.LineSkip


@dataclass(frozen=True, slots=True)
class BasketPricing:
    lines: tuple[PricedLine, ...]
    skipped: tuple[SkippedLine, ...]
    rules_fired: tuple[str, ...]

    @property
    def total(self) -> Decimal:
        return sum((line.line_total for line in self.lines), ZERO)


@dataclass(frozen=True, slots=True)
class OfferListing:
    """An offer a retailer can use right now, and the products it really discounts."""
    offer: OfferFacts
    products: tuple[ProductFacts, ...]


@dataclass(frozen=True, slots=True)
class OrderLine:
    """One product on one past order: the raw material for reorder prediction."""
    order_id: int
    product_id: int
    ordered_at: datetime       # timezone-aware
    qty: int                   # pieces


@dataclass(frozen=True, slots=True)
class ReorderPrediction:
    product_id: int
    purchases: int             # separate days the retailer bought it
    median_gap_days: int
    usual_qty: int             # pieces
    last_ordered_at: datetime  # the latest order's timestamp
    last_ordered_on: date      # Pakistan date
    next_due_on: date          # when they are likely to run out
    remind_on: date


@dataclass(frozen=True, slots=True)
class ReminderMessage:
    """The reorder reminder in both channel forms, built from the same trace."""
    params: tuple[str, ...]  # WhatsApp template placeholders {{1}}..{{5}}: one line each
    text: str                # the whole message as the retailer reads it (in-app chat)


@dataclass(frozen=True, slots=True)
class ReminderPlan:
    """Today's reminder for one retailer: the products due, the priced decision and
    the message, ready for whichever channel delivers it."""
    retailer_id: int
    due: tuple[ReorderPrediction, ...]
    decision: Decision
    message: ReminderMessage


@dataclass(frozen=True, slots=True)
class Suggestion:
    """A reorder suggestion for the dashboard, backed by a saved decision trace."""
    prediction: ReorderPrediction
    product: ProductFacts
    explanation: str
    trace_id: UUID


@dataclass(frozen=True, slots=True)
class EngineFacts:
    """Everything one decision reads, loaded once by the store."""
    products: Mapping[int, ProductFacts] = field(default_factory=dict)
    offers: tuple[OfferFacts, ...] = ()
