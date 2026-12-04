"""The whole Engine with in-memory fakes: no database, no network, a fixed clock."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.contracts import DecisionAction, Intent, IntentItem, Language, RetailerContext
from app.engine import Engine, InvalidQuantity, UnresolvedItem, UnsupportedIntent
from app.engine.explain import TemplateExplainer
from app.engine.types import OrderLine
from tests.engine.builders import NOW, offer, product
from tests.engine.fakes import InMemoryStore, RecordingSink

D = Decimal
SHOP = RetailerContext(retailer_id=3, phone="923001111111", name="Bismillah Kiryana Store", area="Saddar",
                       segment="regular", khata_balance=D("18200.00"))
TEA = product(id=21, name="Tapal Danedar 190g", category="tea", list_price=D("300.00"), floor=D("255.00"))


def make_engine(products=(product(), TEA), offers=(offer(),)):
    store, sink = InMemoryStore(products, offers), RecordingSink()
    return Engine(store=store, explainer=TemplateExplainer(), traces=sink, clock=lambda: NOW), store, sink


def order(*items, kind="order", language=Language.roman_ur, raw="Bhai 2 carton surf excel 1kg chahiye"):
    return Intent(type=kind, language=language, raw_text=raw,
                  items=[IntentItem(product_id=pid, qty=None if qty is None else D(qty), unit="piece")
                         for pid, qty in items])


# ---------------------------------------------------------------- the decision
def test_discounted_order_matches_the_worked_example():
    engine, _, sink = make_engine()
    decision = engine.decide(order((14, 24)), SHOP)

    assert decision.action is DecisionAction.suggest_discount
    item = decision.items[0]
    assert (item.product_id, item.qty, item.unit_price, item.net_unit_price, item.line_total) == (
        14, D(24), D("640.00"), D("614.40"), D("14745.60"))
    assert decision.price == D("14745.60")
    assert [(a.offer_id, a.discount_amount) for a in decision.applied_offers] == [(7, D("614.40"))]
    assert decision.trace_id == str(sink.saved[0].id)


def test_no_offer_means_assist_order_at_list_price():
    engine, _, _ = make_engine(offers=())
    decision = engine.decide(order((21, 2)), SHOP)
    assert decision.action is DecisionAction.assist_order
    assert decision.price == D("600.00") and decision.applied_offers == []


def test_same_offer_on_two_lines_is_reported_once_with_the_total():
    category_offer = offer(id=5, name="2% off detergent", product_id=None, category="detergent",
                           discount_value=D("2"))
    other = product(id=15, name="Ariel 1kg", list_price=D("500.00"), floor=D("400.00"))
    engine, _, _ = make_engine(products=(product(), other), offers=(category_offer,))
    decision = engine.decide(order((14, 1), (15, 1)), SHOP)
    assert [(a.offer_id, a.discount_amount) for a in decision.applied_offers] == [(5, D("22.80"))]  # 12.80 + 10.00


def test_store_is_asked_once_with_the_retailer_and_the_clock_time():
    engine, store, _ = make_engine()
    engine.decide(order((14, 24), (21, 2)), SHOP)
    assert store.calls == [([14, 21], "regular", NOW)]


# ---------------------------------------------------------------- the trace
def test_trace_records_inputs_rules_outcome_and_explanation():
    engine, _, sink = make_engine()
    decision = engine.decide(order((14, 24)), SHOP)
    trace = sink.saved[0]

    assert (trace.kind.value, trace.action, trace.retailer_id) == ("engine", "suggest_discount", 3)
    assert trace.rules_fired == ["list_price:14", "offer_match:7", "offer_pick:7:best_single", "floor_ok:14"]
    assert trace.inputs["now"] == NOW.isoformat()
    assert trace.inputs["retailer"] == {"id": 3, "segment": "regular", "khata_balance": "18200.00"}
    assert trace.inputs["products"]["14"]["floor"] == "544.00"
    assert [o["id"] for o in trace.inputs["offers"]] == [7]
    assert trace.outcome["price"] == "14745.60"
    assert trace.outcome["lines"][0]["offers"] == [
        {"offer_id": 7, "name": "4% off Surf Excel", "discount_per_piece": "25.60", "amount": "614.40"}]
    assert trace.explanation == decision.explanation
    assert (trace.model, trace.prompt_version) == (None, "explain-template-v1")
    assert isinstance(trace.latency_ms, int)


# ---------------------------------------------------------------- the explanation
def test_explanation_in_roman_urdu_and_english():
    engine, _, _ = make_engine()
    assert engine.decide(order((14, 24)), SHOP).explanation == (
        "4% off Surf Excel se aap ki Rs 614.40 ki bachat hui. Kul Rs 14,745.60.")
    assert engine.decide(order((14, 24), language=Language.en), SHOP).explanation == (
        "4% off Surf Excel: you save Rs 614.40. Total Rs 14,745.60.")


def test_explanation_suggests_how_many_more_unlock_an_offer():
    engine, _, _ = make_engine(offers=(offer(name="4% off Surf Excel, 2 cartons", min_qty=24),))
    text = engine.decide(order((14, 20), language=Language.en), SHOP).explanation
    assert text == ("Add 4 more Surf Excel 1kg to get 4% off Surf Excel, 2 cartons. "
                    "Priced at today's list price. Total Rs 12,800.")


def test_explanation_names_skipped_and_capped_items():
    engine, _, _ = make_engine(products=(product(stock=10), product(id=30, name="Old Soap", active=False)),
                               offers=())
    text = engine.decide(order((14, 24), (30, 1), (99, 1), language=Language.en), SHOP).explanation
    assert text == ("Only 10 Surf Excel 1kg in stock, so 10 are priced. Old Soap is no longer sold. "
                    "One item isn't in our catalogue. Priced at today's list price. Total Rs 6,400.")


def test_explanation_never_mentions_the_floor():
    engine, _, sink = make_engine(products=(product(list_price=D("100.00"), floor=D("95.00")),),
                                  offers=(offer(discount_value=D("20")),))
    decision = engine.decide(order((14, 1), language=Language.en), SHOP)
    assert sink.saved[0].outcome["lines"][0]["floor_clamped"] is True
    assert "floor" not in decision.explanation.lower()
    assert decision.items[0].net_unit_price == D("95.00")


# ---------------------------------------------------------------- dashboard offers
def test_available_offers_lists_only_usable_offers_ending_soonest_first():
    open_ended = offer(id=7, name="4% off Surf Excel")
    ends_soon = offer(id=8, name="Tea week", product_id=21, ends_at=NOW + timedelta(days=2))
    ends_later = offer(id=9, name="Rs 20 off Surf", discount_type="flat", discount_value=D("20"),
                       ends_at=NOW + timedelta(days=9))
    gold_only = offer(id=10, name="Gold tea", product_id=21, segment="gold")
    no_floor = offer(id=11, name="Soap", product_id=40)
    soap = product(id=40, name="Soap", floor=None)
    engine, _, sink = make_engine(products=(product(), TEA, soap),
                                  offers=(open_ended, ends_soon, ends_later, gold_only, no_floor))

    listings = engine.available_offers(SHOP)  # SHOP is "regular"
    assert [l.offer.id for l in listings] == [8, 9, 7]
    assert [p.id for p in listings[0].products] == [21]
    assert sink.saved == []  # listing offers decides nothing, so it leaves no trace


# ---------------------------------------------------------------- reorder suggestions
PKT = timezone(timedelta(hours=5))


def purchases(product_id, *days, qty):
    return [OrderLine(order_id=i, product_id=product_id, qty=qty,
                      ordered_at=datetime.fromisoformat(day).replace(hour=11, tzinfo=PKT))
            for i, day in enumerate(days, start=1)]


HISTORY = (purchases(21, "2026-11-03", "2026-11-10", "2026-11-17", "2026-11-24", qty=48)     # due 1 Dec
           + purchases(14, "2026-11-06", "2026-11-16", "2026-11-26", qty=24)                 # due 6 Dec
           + purchases(40, "2026-11-05", "2026-11-12", "2026-11-19", qty=6))                 # inactive


def suggestion_engine():
    store = InMemoryStore(products=(product(), TEA, product(id=40, name="Old Soap", active=False)),
                          history=HISTORY)
    sink = RecordingSink()
    return Engine(store=store, explainer=TemplateExplainer(), traces=sink, clock=lambda: NOW), sink


def test_suggestions_come_soonest_due_first_and_skip_what_cannot_be_ordered():
    engine, _ = suggestion_engine()
    suggestions = engine.reorder_suggestions(SHOP)  # today is 1 Dec in Karachi
    assert [(s.product.id, s.prediction.usual_qty, s.prediction.next_due_on) for s in suggestions] == [
        (21, 48, date(2026, 12, 1)), (14, 24, date(2026, 12, 6))]
    assert [s.explanation for s in suggestions] == [
        "You usually order Tapal Danedar 190g every 7 days, about 48 at a time. "
        "Last ordered 7 days ago, so you may run out today.",
        "You usually order Surf Excel 1kg every 10 days, about 24 at a time. "
        "Last ordered 5 days ago, so you may run out around 6 Dec."]
    assert len(engine.reorder_suggestions(SHOP, limit=1)) == 1


def test_each_suggestion_is_a_traced_decision_and_a_refresh_reuses_it():
    engine, sink = suggestion_engine()
    first = engine.reorder_suggestions(SHOP)
    again = engine.reorder_suggestions(SHOP)

    assert [s.trace_id for s in again] == [s.trace_id for s in first]
    assert len(sink.saved) == 2  # one per suggestion, not per page load
    tea = sink.get(first[0].trace_id)
    assert (tea.kind.value, tea.action, tea.retailer_id) == ("engine", "send_reminder", 3)
    assert tea.rules_fired == ["reorder_pattern:21:4x:7d", "reorder_due:21:2026-12-01"]
    assert tea.inputs["purchases"][0] == {"on": "2026-11-03", "qty": 48}
    assert tea.explanation == first[0].explanation


def test_no_history_means_no_suggestions():
    engine, _, _ = make_engine()
    assert engine.reorder_suggestions(SHOP) == []


# ---------------------------------------------------------------- what decide() accepts
@pytest.mark.parametrize("kind", ["confirm", "cancel", "greeting", "khata_query", "other"])
def test_intents_routed_elsewhere_are_rejected_loudly(kind):
    engine, _, sink = make_engine()
    with pytest.raises(UnsupportedIntent):
        engine.decide(Intent(type=kind, raw_text="haan"), SHOP)
    assert sink.saved == []


def test_items_must_be_resolved_to_a_product():
    engine, _, _ = make_engine()
    intent = Intent(type="order", raw_text="surf", items=[IntentItem(query="surf", qty=D(2))])
    with pytest.raises(UnresolvedItem):
        engine.decide(intent, SHOP)


@pytest.mark.parametrize("qty, unit", [(D("0.5"), "piece"), (D(0), "piece"), (D(2), "carton")])
def test_quantities_must_be_whole_pieces(qty, unit):
    engine, _, _ = make_engine()
    intent = Intent(type="order", raw_text="x", items=[IntentItem(product_id=14, qty=qty, unit=unit)])
    with pytest.raises(InvalidQuantity):
        engine.decide(intent, SHOP)


def test_missing_quantity_prices_one_piece_and_says_so_in_the_trace():
    engine, _, sink = make_engine()
    decision = engine.decide(order((14, None), kind="price_query", raw="surf ka rate?"), SHOP)
    assert decision.items[0].qty == D(1)
    assert sink.saved[0].rules_fired[0] == "qty_defaulted:14"


def test_negotiate_prices_normally_and_says_bargaining_comes_later():
    engine, _, sink = make_engine()
    decision = engine.decide(order((14, 24), kind="negotiate", language=Language.en, raw="thora kam karo"), SHOP)
    assert decision.action is DecisionAction.negotiate
    assert decision.price == D("14745.60")
    assert sink.saved[0].rules_fired[0] == "negotiate_not_yet"
    assert decision.explanation.startswith("Bargaining on WhatsApp is coming soon")


def test_nothing_to_price_asks_what_they_need():
    engine, store, _ = make_engine()
    decision = engine.decide(Intent(type="price_query", language=Language.roman_ur, raw_text="rate list bhejo"), SHOP)
    assert decision.items == [] and decision.price == 0
    assert decision.explanation == "Bataiye kaun si cheezein chahiye."
