"""The vocabulary of `rules_fired`.

Every step the engine takes is recorded as a short rule id, in order, in the
decision trace. The explanation is worded from these ids, and the FYP-II
evaluation checks explanations against them, so the ids are built only here.
"""
from datetime import date
from enum import StrEnum


class OfferSkip(StrEnum):
    """Why an offer did not apply to a line."""
    NOT_TARGETED = "not_targeted"  # for another product or category: never logged
    INACTIVE = "inactive"
    NOT_STARTED = "not_started"
    EXPIRED = "expired"
    SEGMENT = "segment"
    MIN_QTY = "min_qty"


class LineSkip(StrEnum):
    """Why a requested product could not be priced at all."""
    UNKNOWN = "unknown"
    INACTIVE = "inactive"
    OUT_OF_STOCK = "out_of_stock"
    EXPIRED = "expired"            # past its due date: never sold (decided 4 Dec 2026)


class Pick(StrEnum):
    """How a chosen offer won its place."""
    BEST_SINGLE = "best_single"
    STACKED = "stacked"


def reorder_pattern(product_id: int, purchases: int, gap_days: int) -> str:
    """Bought on `purchases` separate days, usually every `gap_days` days."""
    return f"reorder_pattern:{product_id}:{purchases}x:{gap_days}d"


def reorder_due(product_id: int, due_on: date) -> str:
    return f"reorder_due:{product_id}:{due_on.isoformat()}"


def qty_defaulted(product_id: int) -> str:
    """The message named a product but no quantity: priced as one piece."""
    return f"qty_defaulted:{product_id}"


def negotiate_not_yet() -> str:
    """Bargaining is FYP-II: the line is priced normally and the reply says so."""
    return "negotiate_not_yet"


def list_price(product_id: int) -> str:
    return f"list_price:{product_id}"


def line_skipped(product_id: int, reason: LineSkip) -> str:
    return f"skip:{product_id}:{reason}"


def stock_capped(product_id: int, stock: int) -> str:
    return f"stock_capped:{product_id}:{stock}"


def offer_match(offer_id: int) -> str:
    return f"offer_match:{offer_id}"


def offer_skip(offer_id: int, reason: OfferSkip) -> str:
    return f"offer_skip:{offer_id}:{reason}"


def offer_pick(offer_id: int, how: Pick) -> str:
    return f"offer_pick:{offer_id}:{how}"


def offer_dropped(offer_id: int) -> str:
    """A chosen offer that gave nothing because the floor was already reached."""
    return f"offer_dropped:{offer_id}:floor"


def floor_ok(product_id: int) -> str:
    return f"floor_ok:{product_id}"


def floor_clamped(product_id: int) -> str:
    return f"floor_clamped:{product_id}"


def floor_missing(product_id: int) -> str:
    """No floor set: no offer is applied to this product (safe default)."""
    return f"floor_missing:{product_id}"


def floor_invalid(product_id: int) -> str:
    """Floor above the list price (bad data): no offer is applied."""
    return f"floor_invalid:{product_id}"
