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
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from app.contracts import (AppliedOffer, Decision, DecisionAction, DecisionItem, DecisionTrace, Intent, IntentItem,
                           IntentType, Language, RetailerContext, TraceKind)
from app.engine import rules
from app.engine.explain import reminder_message
from app.engine.ports import PKT, Clock, EngineStore, Explainer, TraceSink, utc_now
from app.engine.pricing import is_expired, offer_beneficiaries, price_basket
from app.engine.reorder import (LAPSED_AFTER_GAPS, MIN_PURCHASES, REMIND_DAYS_BEFORE, due_for_reminder,
                                predict_reorder, purchases_by_day)
from app.engine.types import (BasketPricing, EngineFacts, LineInput, OfferListing, OrderLine, PricingContext,
                              ProductFacts, ReminderPlan, ReorderPrediction, Suggestion)

# The intent types decide() prices. Everything else (confirm, cancel, greeting,
# khata_query, other) is routed elsewhere by the WhatsApp agent.
HANDLED_INTENTS = frozenset({IntentType.order, IntentType.reorder, IntentType.price_query, IntentType.negotiate})
PIECE_UNITS = frozenset({None, "piece", "pieces"})
HISTORY_DAYS = 120  # how far back reorder prediction looks
# Fixed namespace for suggestion trace ids. Never change it: existing trace ids depend on it.
SUGGESTION_NAMESPACE = uuid.UUID("6f1c2a4e-8b0d-4c57-9a2e-3d7f5b1e9c40")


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
        trace = self._explained(trace, intent.language, started)
        # 4. write
        trace_id = self._traces.save(trace)
        return _decision(action, basket, trace.explanation, trace_id)

    def plan_reminder(self, retailer: RetailerContext, language: Language = Language.roman_ur
                      ) -> ReminderPlan | None:
        """Today's reorder reminder for this retailer, or None if nothing is due.

        Every product whose reminder day has come (and that has not been reminded for
        this due date) goes into one message, at its usual quantity, priced with
        today's offers and floors exactly like decide(). Products that cannot be
        ordered are left out. Saves one `send_reminder` trace; the caller commits and
        records the reminders.
        """
        started = time.perf_counter()
        now = self._clock()
        today = now.astimezone(PKT).date()
        history = self._store.order_history(retailer.retailer_id, since=now - timedelta(days=HISTORY_DAYS))
        reminded = self._store.reminded_dues(retailer.retailer_id, since=today - timedelta(days=HISTORY_DAYS))
        due = due_for_reminder(predict_reorder(history, today), today, reminded)
        if not due:
            return None

        intent = Intent(type=IntentType.reorder, language=language, raw_text="[scheduled reminder]",
                        items=[IntentItem(product_id=p.product_id, qty=Decimal(p.usual_qty), unit="piece")
                               for p in due])
        lines, _ = _line_inputs(intent)
        facts = self._store.pricing_facts([line.product_id for line in lines], retailer.segment, now)
        basket = price_basket(lines, facts, PricingContext(segment=retailer.segment, now=now))
        priced = {line.product.id for line in basket.lines}
        due = [p for p in due if p.product_id in priced]
        if not due:
            return None  # nothing due can be ordered today: no message

        action = DecisionAction.send_reminder
        outcome = _outcome(action, basket, facts, lines)
        outcome["today"] = today.isoformat()
        outcome["shop"] = retailer.name
        outcome["reminder"] = [_prediction(p, facts.products[p.product_id].name) for p in due]
        trace = DecisionTrace(
            id=uuid.uuid4(), kind=TraceKind.engine, action=action.value, retailer_id=retailer.retailer_id,
            inputs={**_inputs(intent, retailer, facts, now.isoformat()),
                    "purchases": {str(p.product_id): _purchase_days(history, p.product_id) for p in due},
                    "policy": _policy()},
            rules_fired=[*(rule for p in due for rule in (
                rules.reorder_pattern(p.product_id, p.purchases, p.median_gap_days),
                rules.reorder_due(p.product_id, p.next_due_on))), *basket.rules_fired],
            outcome=outcome)
        trace = self._explained(trace, language, started)
        trace_id = self._traces.save(trace)
        return ReminderPlan(retailer_id=retailer.retailer_id, due=tuple(due),
                            decision=_decision(action, basket, trace.explanation, trace_id),
                            message=reminder_message(outcome))

    def _explained(self, trace: DecisionTrace, language: Language, started: float) -> DecisionTrace:
        """The trace with its explanation, the model that wrote it, and the total latency."""
        explanation = self._explainer.explain(trace, language)
        return trace.model_copy(update={
            "explanation": explanation.text, "model": explanation.model,
            "prompt_version": explanation.prompt_version,
            "latency_ms": round((time.perf_counter() - started) * 1000)})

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

    def reorder_suggestions(self, retailer: RetailerContext, limit: int = 4) -> list[Suggestion]:
        """What the retailer will probably need soon, soonest due first, for the dashboard.

        Each suggestion is a decision with a saved trace. Its id is derived from
        (retailer, product, predicted due date), so refreshing the page reuses the
        same trace instead of writing a new one; when the retailer reorders and the
        due date moves, that is a new decision and gets a new trace. The caller
        commits. Worded in English, the web app's language.
        """
        now = self._clock()
        today = now.astimezone(PKT).date()
        history = self._store.order_history(retailer.retailer_id, since=now - timedelta(days=HISTORY_DAYS))
        predictions = predict_reorder(history, today)
        if not predictions:
            return []
        facts = self._store.pricing_facts([p.product_id for p in predictions], retailer.segment, now)
        ctx = PricingContext(segment=retailer.segment, now=now)

        suggestions: list[Suggestion] = []
        for prediction in predictions:
            product = facts.products.get(prediction.product_id)
            if product is None or not product.active or product.stock <= 0 or is_expired(product, ctx):
                continue  # never suggest what cannot be ordered
            trace_id = uuid.uuid5(SUGGESTION_NAMESPACE, f"{retailer.retailer_id}:{product.id}:"
                                                        f"{prediction.next_due_on.isoformat()}")
            trace = self._traces.get(trace_id) or self._new_suggestion(trace_id, retailer, prediction, product,
                                                                       history, today)
            suggestions.append(Suggestion(prediction, product, trace.explanation, trace_id))
            if len(suggestions) == limit:
                break
        return suggestions

    def _new_suggestion(self, trace_id: uuid.UUID, retailer: RetailerContext, prediction: ReorderPrediction,
                        product: ProductFacts, history: list[OrderLine], today: date) -> DecisionTrace:
        started = time.perf_counter()
        trace = DecisionTrace(
            id=trace_id, kind=TraceKind.engine, action=DecisionAction.send_reminder.value,
            retailer_id=retailer.retailer_id,
            inputs={
                "retailer": {"id": retailer.retailer_id, "segment": retailer.segment},
                "today": today.isoformat(),
                "product": {"id": product.id, "name": product.name, "active": product.active,
                            "stock": product.stock},
                "purchases": _purchase_days(history, product.id),
                "policy": _policy(),
            },
            rules_fired=[rules.reorder_pattern(product.id, prediction.purchases, prediction.median_gap_days),
                         rules.reorder_due(product.id, prediction.next_due_on)],
            outcome={"action": DecisionAction.send_reminder.value, "today": today.isoformat(),
                     "prediction": _prediction(prediction, product.name)})
        trace = self._explained(trace, Language.en, started)
        self._traces.save_once(trace)
        return trace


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


def _prediction(p: ReorderPrediction, name: str) -> dict[str, Any]:
    return {"product_id": p.product_id, "name": name, "purchases": p.purchases,
            "median_gap_days": p.median_gap_days, "usual_qty": p.usual_qty,
            "last_ordered_on": p.last_ordered_on.isoformat(), "next_due_on": p.next_due_on.isoformat(),
            "remind_on": p.remind_on.isoformat()}


def _purchase_days(history: list[OrderLine], product_id: int) -> list[dict[str, Any]]:
    days = purchases_by_day(line for line in history if line.product_id == product_id).get(product_id, {})
    return [{"on": day.isoformat(), "qty": qty} for day, qty in sorted(days.items())]


def _policy() -> dict[str, int]:
    return {"min_purchases": MIN_PURCHASES, "remind_days_before": REMIND_DAYS_BEFORE,
            "lapsed_after_gaps": LAPSED_AFTER_GAPS, "history_days": HISTORY_DAYS}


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
                        "amount": _money(a.amount), "min_qty": a.min_qty, "segment": a.segment}
                       for a in line.offers],
            "near_misses": [{"offer_id": m.offer_id, "name": m.name, "reason": m.reason.value, "min_qty": m.min_qty,
                             "saving_per_piece": _money(m.saving_per_piece)} for m in line.near_misses],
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
