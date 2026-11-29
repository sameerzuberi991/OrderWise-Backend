"""Core engine (Faizan). `decide` is the one entry point the other modules call.

FAKE FOR NOW: it prices items at today's list price from the database and applies
no offers, in the agreed shape, so the WhatsApp agent and the dashboards can be
built before the real engine exists. Replace the body, keep the signature:
decide(intent, retailer, db) (decision G1). FYP-I offers are per line only (G5).
"""
import uuid
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts import Decision, DecisionAction, DecisionItem, Intent, IntentType, RetailerContext
from app.models import Product


def decide(intent: Intent, retailer: RetailerContext, db: Session) -> Decision:
    trace_id = str(uuid.uuid4())

    if intent.type in (IntentType.order, IntentType.reorder):
        ids = [i.product_id for i in intent.items if i.product_id is not None]
        products = {p.id: p for p in db.scalars(select(Product).where(Product.id.in_(ids), Product.active.is_(True)))}
        items = []
        for i in intent.items:
            p = products.get(i.product_id)
            if p is None:
                continue
            qty = i.qty or Decimal(1)
            items.append(DecisionItem(product_id=p.id, name=p.name, qty=qty, unit_price=p.unit_price,
                                      net_unit_price=p.unit_price, line_total=p.unit_price * qty))
        return Decision(
            action=DecisionAction.assist_order,
            items=items,
            price=sum((i.line_total for i in items), Decimal(0)),
            explanation="[fake] Priced at today’s list price; offers are not applied yet.",
            trace_id=trace_id,
        )

    if intent.type == IntentType.negotiate:
        return Decision(action=DecisionAction.negotiate, price=Decimal(0),
                        explanation="[fake] Negotiation is not built yet (FYP-II).", trace_id=trace_id)

    return Decision(action=DecisionAction.assist_order, price=Decimal(0),
                    explanation="[fake] Nothing to price for this message.", trace_id=trace_id)
