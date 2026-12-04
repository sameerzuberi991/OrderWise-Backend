"""The Engine: the one place a price is decided.

    engine = build_engine(db)                  # or `engine: Engine = Depends(get_engine)`
    decision = engine.decide(intent, retailer)
    db.commit()                                # the caller owns the transaction

decide() runs in four phases so no database connection is held while the
explanation is written (that becomes an LLM call):
    1. read      the store loads products and offers in its own short session
    2. evaluate  pure pricing (app/engine/pricing.py)
    3. explain   the explainer words it from the trace alone
    4. write     the trace goes into the caller's session; the caller commits
"""
import time
import uuid
from decimal import Decimal
from typing import Any

from app.contracts import (AppliedOffer, Decision, DecisionAction, DecisionItem, DecisionTrace, Intent, IntentType,
                           RetailerContext, TraceKind)
from app.engine import rules
from app.engine.ports import Clock, EngineStore, Explainer, TraceSink, utc_now
from app.engine.pricing import offer_beneficiaries, price_basket
from app.engine.types import BasketPricing, EngineFacts, LineInput, OfferListing, PricingContext

# The intent types decide() prices. Everything else (confirm, cancel, greeting,
# khata_query, other) is routed elsewhere by the WhatsApp agent.
HANDLED_INTENTS = frozenset({IntentType.order, IntentType.reorder, IntentType.price_query, IntentType.negotiate})
PIECE_UNITS = frozenset({None, "piece", "pieces"})


class EngineError(Exception):
    """decide() was called with something it cannot price. A caller bug, not the retailer's mistake."""


class UnsupportedIntent(EngineError):
    pass


class UnresolvedItem(EngineError):
    pass


class InvalidQuantity(EngineError):
    pass


class Engine:
    def __init__(self, store: EngineStore, explainer: Explainer, traces: TraceSink, clock: Clock = utc_now):
        self._store = store
        self._explainer = explainer
        self._traces = traces
        self._clock = clock

    def decide(self, intent: Intent, retailer: RetailerContext) -> Decision:
        started = time.perf_counter()
        if intent.type not in HANDLED_INTENTS:
            raise UnsupportedIntent(f"decide() does not handle '{intent.type.value}' intents; route them elsewhere")
        lines, intake_rules = _line_inputs(intent)

        # 1. read
        now = self._clock()
        facts = self._store.pricing_facts([line.product_id for line in lines], retailer.segment, now)
        # 2. evaluate
        basket = price_basket(lines, facts, PricingContext(segment=retailer.segment, now=now))
        action = _choose_action(intent, basket)
        fired = intake_rules + ([rules.negotiate_not_yet()] if action is DecisionAction.negotiate else [])
        trace = DecisionTrace(
            id=uuid.uuid4(), kind=TraceKind.engine, action=action.value, retailer_id=retailer.retailer_id,
            inputs=_inputs(intent, retailer, facts, now.isoformat()),
            rules_fired=[*fired, *basket.rules_fired],
            outcome=_outcome(action, basket, facts, lines))
        # 3. explain
        explanation = self._explainer.explain(trace, intent.language)
        trace = trace.model_copy(update={
            "explanation": explanation.text, "model": explanation.model,
            "prompt_version": explanation.prompt_version,
            "latency_ms": round((time.perf_counter() - started) * 1000)})
        # 4. write
        trace_id = self._traces.save(trace)
        return _decision(action, basket, explanation.text, trace_id)

    def available_offers(self, retailer: RetailerContext) -> list[OfferListing]:
        """Offers this retailer can use right now, each with the products it really
        discounts. Same rules as decide(), so the dashboard never shows an offer that
        WhatsApp would refuse. Read-only: it decides nothing, so it leaves no trace."""
        now = self._clock()
        ctx = PricingContext(segment=retailer.segment, now=now)
        facts = self._store.offer_catalogue(retailer.segment, now)
        products = list(facts.products.values())
        listings = [OfferListing(offer, found) for offer in facts.offers
                    if (found := offer_beneficiaries(offer, products, ctx))]
        # Ending soonest first, open-ended last.
        return sorted(listings, key=lambda l: (l.offer.ends_at is None, l.offer.ends_at or now, l.offer.id))


# ---------------------------------------------------------------- intake
def _line_inputs(intent: Intent) -> tuple[list[LineInput], list[str]]:
    """Turn the Intent's items into whole-piece lines. The language layer must have
    resolved every product and converted cartons, petis and dozens to pieces (G3)."""
    lines: list[LineInput] = []
    fired: list[str] = []
    for item in intent.items:
        if item.product_id is None:
            raise UnresolvedItem(f"item {item.query!r} has no product_id; resolve products before decide()")
        if item.unit not in PIECE_UNITS:
            raise InvalidQuantity(f"item {item.product_id} is in '{item.unit}'; convert to pieces before decide()")
        if item.qty is None:
            fired.append(rules.qty_defaulted(item.product_id))
            qty = 1
        elif item.qty <= 0 or item.qty != item.qty.to_integral_value():
            raise InvalidQuantity(f"item {item.product_id} has quantity {item.qty}; it must be a whole number of pieces")
        else:
            qty = int(item.qty)
        lines.append(LineInput(item.product_id, qty))
    return lines, fired


def _choose_action(intent: Intent, basket: BasketPricing) -> DecisionAction:
    if intent.type is IntentType.negotiate:
        return DecisionAction.negotiate
    if any(line.offers for line in basket.lines):
        return DecisionAction.suggest_discount
    return DecisionAction.assist_order


# ---------------------------------------------------------------- trace contents
# Money is stored as strings in the trace so it replays exactly; the API turns it into numbers.
def _money(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _inputs(intent: Intent, retailer: RetailerContext, facts: EngineFacts, now: str) -> dict[str, Any]:
    """A complete snapshot of what the decision was based on, enough to replay it."""
    return {
        "intent": intent.model_dump(mode="json"),
        "retailer": {"id": retailer.retailer_id, "segment": retailer.segment,
                     "khata_balance": _money(retailer.khata_balance)},
        "now": now,
        "products": {str(p.id): {"name": p.name, "category": p.category, "list_price": _money(p.list_price),
                                 "floor": _money(p.floor), "stock": p.stock, "active": p.active}
                     for p in facts.products.values()},
        "offers": [{"id": o.id, "name": o.name, "product_id": o.product_id, "category": o.category,
                    "discount_type": o.discount_type, "discount_value": _money(o.discount_value),
                    "min_qty": o.min_qty, "segment": o.segment, "starts_at": o.starts_at.isoformat(),
                    "ends_at": o.ends_at.isoformat() if o.ends_at else None, "stackable": o.stackable}
                   for o in facts.offers],
    }


def _outcome(action: DecisionAction, basket: BasketPricing, facts: EngineFacts,
             lines: list[LineInput]) -> dict[str, Any]:
    requested: dict[int, int] = {}
    for line in lines:
        requested[line.product_id] = requested.get(line.product_id, 0) + line.qty
    return {
        "action": action.value,
        "price": _money(basket.total),
        "lines": [{
            "product_id": line.product.id, "name": line.product.name,
            "requested": requested[line.product.id], "qty": line.qty,
            "list_price": _money(line.list_price), "net_price": _money(line.net_price),
            "line_total": _money(line.line_total), "floor_clamped": line.floor_clamped,
            "offers": [{"offer_id": a.offer_id, "name": a.name, "discount_per_piece": _money(a.discount_per_piece),
                        "amount": _money(a.amount)} for a in line.offers],
            "near_misses": [{"offer_id": m.offer_id, "name": m.name, "reason": m.reason.value, "min_qty": m.min_qty}
                            for m in line.near_misses],
        } for line in basket.lines],
        "skipped": [{"product_id": s.product_id, "qty": s.qty, "reason": s.reason.value,
                     "name": p.name if (p := facts.products.get(s.product_id)) else None}
                    for s in basket.skipped],
    }


def _decision(action: DecisionAction, basket: BasketPricing, explanation: str, trace_id: uuid.UUID) -> Decision:
    applied: dict[int, AppliedOffer] = {}
    for line in basket.lines:
        for a in line.offers:
            seen = applied.get(a.offer_id)
            total = a.amount + (seen.discount_amount if seen else Decimal(0))
            applied[a.offer_id] = AppliedOffer(offer_id=a.offer_id, name=a.name, discount_amount=total)
    return Decision(
        action=action,
        items=[DecisionItem(product_id=line.product.id, name=line.product.name, qty=Decimal(line.qty),
                            unit_price=line.list_price, net_unit_price=line.net_price, line_total=line.line_total)
               for line in basket.lines],
        price=basket.total,
        applied_offers=list(applied.values()),
        explanation=explanation,
        trace_id=str(trace_id),
    )
