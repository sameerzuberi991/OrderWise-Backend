"""What the retailer dashboard shows from the engine: offers that apply to a
retailer, and reorder suggestions. Each comes with a plain-language explanation.
The function signatures and returned shapes are what the dashboard is built on.

Offers come from `Engine.available_offers`, so the dashboard lists exactly the
offers the chat would apply. Suggestions come from `Engine.reorder_suggestions`:
when each product is likely to run out, from the gaps between past orders.
"""
from datetime import datetime

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.contracts import Money, RetailerContext
from app.engine.explain import describe_offer
from app.engine.types import OfferListing
from app.engine.wiring import build_engine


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
    unit_price: Money            # today's list price; offers are applied when the order is priced
    quantity: int                # the usual quantity, in pieces
    times_ordered: int           # separate days it was bought
    last_ordered_at: datetime
    explanation: str
    trace_id: str | None = None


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
    """Up to `limit` products the retailer will probably need soon, soonest due first.
    Saves a trace for each new suggestion into `db`: the caller commits."""
    return [ReorderSuggestion(
        product_id=s.product.id, name=s.product.name, unit_price=s.product.list_price,
        quantity=s.prediction.usual_qty, times_ordered=s.prediction.purchases,
        last_ordered_at=s.prediction.last_ordered_at, explanation=s.explanation, trace_id=str(s.trace_id))
        for s in build_engine(db).reorder_suggestions(retailer, limit=limit)]
