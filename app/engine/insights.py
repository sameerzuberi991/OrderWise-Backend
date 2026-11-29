"""What the retailer dashboard shows from the engine: offers that apply to a
retailer, and reorder suggestions. Each comes with a plain-language explanation.

STAND-IN FOR NOW (Faizan replaces): offers are read straight from the offers
table, and suggestions use the prototype's rule (the retailer's most-ordered
products at their usual quantity) with no stock-out prediction. Keep the
function signatures and the returned shapes; the dashboard is built on them.
"""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal

from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.contracts import Money, RetailerContext
from app.models import Offer, Product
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


def _discount_text(offer: Offer) -> str:
    if offer.discount_type == "percent":
        return f"{offer.discount_value.normalize():f}% off"
    return f"Rs {offer.discount_value:,.0f} off each"


def offers_for(db: Session, retailer: RetailerContext) -> list[OfferView]:
    now = datetime.now(timezone.utc)
    q = (select(Offer, Product.name)
         .outerjoin(Product, Offer.product_id == Product.id)
         .where(Offer.active.is_(True), Offer.starts_at <= now,
                or_(Offer.ends_at.is_(None), Offer.ends_at > now),
                or_(Offer.retailer_segment.is_(None), Offer.retailer_segment == retailer.segment),
                or_(Offer.product_id.is_(None), Product.active.is_(True)))
         .order_by(Offer.ends_at.asc().nulls_last(), Offer.id))
    views = []
    for offer, product_name in db.execute(q).all():
        applies_to = product_name or (f"All {offer.category}" if offer.category else "Everything")
        reason = [f"{_discount_text(offer)} on {applies_to.lower() if not product_name else applies_to}"]
        if offer.min_qty > 1:
            reason.append(f"when you order {offer.min_qty} or more")
        if offer.retailer_segment:
            reason.append(f"because you are a {offer.retailer_segment} retailer")
        if offer.ends_at:
            reason.append(f"until {offer.ends_at.astimezone(timezone.utc):%d %b}")
        views.append(OfferView(offer_id=offer.id, name=offer.name, applies_to=applies_to,
                               product_id=offer.product_id, discount_type=offer.discount_type,
                               discount_value=offer.discount_value, min_qty=offer.min_qty,
                               ends_at=offer.ends_at, explanation=" ".join(reason) + "."))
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
