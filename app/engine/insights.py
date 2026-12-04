"""What the retailer dashboard shows from the engine: offers that apply to a
retailer, and reorder suggestions. Each comes with a plain-language explanation.
The function signatures and returned shapes are what the dashboard is built on.

Offers come from `Engine.available_offers`, so the dashboard lists exactly the
offers WhatsApp would apply. STAND-IN FOR NOW: suggestions still use the
prototype's rule (most-ordered products at their usual quantity) until
reorder prediction lands.
"""
from collections import defaultdict
from datetime import datetime

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.contracts import Money, RetailerContext
from app.engine.explain import describe_offer
from app.engine.types import OfferListing
from app.engine.wiring import build_engine
from app.services.orders import load_orders


class OfferView(BaseModel):
    offer_id: int
    name: str
    applies_to: str              # product name, "All <category>", or "Everything"
    product_id: int | None
    discount_type: str           # percent | flat
    discount_value: Money
    min_qty: int
    ends_at: datetime | None
    explanation: str


class ReorderSuggestion(BaseModel):
    product_id: int
    name: str
    unit_price: Money
    quantity: int
    times_ordered: int
    last_ordered_at: datetime
    explanation: str
    trace_id: str | None = None  # set once suggestions are logged as decisions


def _applies_to(listing: OfferListing) -> str:
    offer = listing.offer
    if offer.product_id is not None:
        return listing.products[0].name
    return f"All {offer.category}" if offer.category else "Everything"


def offers_for(db: Session, retailer: RetailerContext) -> list[OfferView]:
    """Offers this retailer can use now, ending soonest first. Read-only."""
    views = []
    for listing in build_engine(db).available_offers(retailer):
        offer, applies_to = listing.offer, _applies_to(listing)
        views.append(OfferView(
            offer_id=offer.id, name=offer.name, applies_to=applies_to, product_id=offer.product_id,
            discount_type=offer.discount_type, discount_value=offer.discount_value, min_qty=offer.min_qty,
            ends_at=offer.ends_at,
            explanation=describe_offer(offer, applies_to, targets_one_product=offer.product_id is not None)))
    return views


def reorder_suggestions(db: Session, retailer: RetailerContext, limit: int = 4) -> list[ReorderSuggestion]:
    stats: dict[int, dict] = defaultdict(lambda: {"qty": 0, "orders": 0, "last": None, "product": None})
    for order in load_orders(db, retailer_id=retailer.retailer_id):
        for item in order.items:
            s = stats[item.product_id]
            s["qty"] += item.quantity
            s["orders"] += 1
            s["product"] = item.product
            if s["last"] is None or order.created_at > s["last"]:
                s["last"] = order.created_at

    ranked = sorted((s for s in stats.values() if s["product"].active),
                    key=lambda s: (-s["qty"], s["product"].name))[:limit]
    out = []
    for s in ranked:
        usual = max(1, round(s["qty"] / s["orders"]))
        out.append(ReorderSuggestion(
            product_id=s["product"].id, name=s["product"].name, unit_price=s["product"].unit_price,
            quantity=usual, times_ordered=s["orders"], last_ordered_at=s["last"],
            explanation=(f"You have ordered this {s['orders']} time{'s' if s['orders'] != 1 else ''}, "
                         f"usually {usual} at a time. Last ordered {s['last']:%d %b}.")))
    return out
