"""Core engine (Faizan). `decide` is the one entry point the other modules call.

FAKE FOR NOW: it returns canned data in the agreed shape so the WhatsApp agent
and the dashboards can be built before the real engine exists. Replace the body,
keep the signature.
"""
import uuid
from decimal import Decimal

from app.contracts import (AppliedOffer, Decision, DecisionAction, DecisionItem, Intent,
                           IntentType, RetailerContext)

FAKE_UNIT_PRICE = Decimal("150.00")


def decide(intent: Intent, retailer: RetailerContext) -> Decision:
    trace_id = str(uuid.uuid4())

    if intent.type in (IntentType.order, IntentType.reorder):
        items = [
            DecisionItem(
                product_id=item.product_id or 0,
                name=item.query or f"Product {item.product_id}",
                qty=item.qty or Decimal(1),
                unit_price=FAKE_UNIT_PRICE,
                line_total=FAKE_UNIT_PRICE * (item.qty or Decimal(1)),
            )
            for item in intent.items
        ]
        subtotal = sum((i.line_total for i in items), Decimal(0))
        if subtotal >= 1000:
            discount = (subtotal * Decimal("0.05")).quantize(Decimal("0.01"))
            return Decision(
                action=DecisionAction.suggest_discount,
                items=items,
                price=subtotal - discount,
                applied_offers=[AppliedOffer(offer_id=0, name="5% off orders over Rs 1,000", discount_amount=discount)],
                explanation=f"[fake] {retailer.name} gets 5% off because the order is over Rs 1,000.",
                trace_id=trace_id,
            )
        return Decision(
            action=DecisionAction.assist_order,
            items=items,
            price=subtotal,
            explanation="[fake] Priced at list price; no offer applies to this basket.",
            trace_id=trace_id,
        )

    if intent.type == IntentType.negotiate:
        return Decision(
            action=DecisionAction.negotiate,
            price=Decimal(0),
            explanation="[fake] Negotiation is not built yet (FYP-II).",
            trace_id=trace_id,
        )

    return Decision(
        action=DecisionAction.assist_order,
        price=Decimal(0),
        explanation="[fake] Nothing to price for this message.",
        trace_id=trace_id,
    )
