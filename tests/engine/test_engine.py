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
        {"offer_id": 7, "name": "4% off Surf Excel", "discount_per_piece": "25.60", "amount": "614.40",
         "min_qty": 1, "segment": None}]
    assert trace.explanation == decision.explanation
    assert (trace.model, trace.prompt_version) == (None, "explain-template-v2")
    assert isinstance(trace.latency_ms, int)


# ---------------------------------------------------------------- the explanation: why only
# The chat agent's reply already lists every price, offer and the total, so the
# engine's explanation says only why.
def test_explanation_says_why_an_offer_applied_in_roman_urdu_and_english():
    engine, _, _ = make_engine()
    assert engine.decide(order((14, 24)), SHOP).explanation == (
        "Surf Excel 1kg pe abhi discount chal raha hai, laga diya hai.")
    assert engine.decide(order((14, 24), language=Language.en), SHOP).explanation == (
        "There's a discount on Surf Excel 1kg right now, so it's applied.")


@pytest.mark.parametrize("conditions, text", [
    (dict(min_qty=12), "Aap ne Surf Excel 1kg 12 ya zyada liye hain, isliye discount laga diya hai."),
    (dict(segment="regular"), "Surf Excel 1kg pe yeh discount regular customers ke liye hai, aap ko mil gaya."),
])
def test_explanation_names_the_condition_the_offer_needed(conditions, text):
    engine, _, _ = make_engine(offers=(offer(**conditions),))
    assert engine.decide(order((14, 24)), SHOP).explanation == text


def test_explanation_suggests_how_many_more_unlock_an_offer():
    engine, _, _ = make_engine(offers=(offer(name="4% off Surf Excel, 2 cartons", min_qty=24),))
    assert engine.decide(order((14, 20), language=Language.en), SHOP).explanation == (
        "Add just 4 more Surf Excel 1kg and you'll get Rs 25.60 off every piece.")
    assert engine.decide(order((14, 20)), SHOP).explanation == (
        "Bas 4 aur Surf Excel 1kg le lein to har piece pe Rs 25.60 kam ho jayenge.")


def test_explanation_names_skipped_and_capped_items():
    engine, _, _ = make_engine(products=(product(stock=10), product(id=30, name="Old Soap", active=False)),
                               offers=())
    text = engine.decide(order((14, 24), (30, 1), (99, 1), language=Language.en), SHOP).explanation
    assert text == ("Only 10 Surf Excel 1kg left in stock, so I've put 10. "
                    "We don't stock Old Soap any more, so it's not in the order. "
                    "Couldn't find one item, could you type its name again?")


def test_nothing_to_explain_means_an_empty_explanation():
    engine, _, sink = make_engine(offers=())
    decision = engine.decide(order((21, 2)), SHOP)
    assert decision.explanation == "" and sink.saved[0].explanation == ""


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
        "Your last order was 7 days ago, so you may run out today.",
        "You usually order Surf Excel 1kg every 10 days, about 24 at a time. "
        "Your last order was 5 days ago, so you may run out around 6 Dec."]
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


def reminder_engine(clock=NOW, reminded=(), tea=TEA):
    tea_offer = offer(id=8, name="Rs 20 off tea", product_id=21, discount_type="flat", discount_value=D("20"),
                      min_qty=12)
    store = InMemoryStore(products=(product(), tea), offers=(tea_offer,), history=HISTORY, reminded=reminded)
    sink = RecordingSink()
    return Engine(store=store, explainer=TemplateExplainer(), traces=sink, clock=lambda: clock), sink


def test_reminder_bundles_what_is_due_prices_it_and_explains_why_now():
    engine, sink = reminder_engine()  # 1 Dec: tea is due today, Surf Excel not until 6 Dec
    plan = engine.plan_reminder(SHOP)

    assert [p.product_id for p in plan.due] == [21]
    decision = plan.decision
    assert decision.action is DecisionAction.send_reminder
    assert [(i.product_id, i.qty, i.net_unit_price) for i in decision.items] == [(21, D(48), D("280.00"))]
    assert decision.price == D("13440.00")
    assert plan.message.params == ("Bismillah Kiryana Store", "jald", "Tapal Danedar 190g (48 pcs)",
                                   "Is baar Tapal Danedar 190g pe Rs 20 per piece discount hai, aap ke Rs 960 bachenge.",
                                   "Rs 13,440")
    assert decision.explanation == plan.message.text == (  # the trace records exactly what the retailer reads
        "Assalam o Alaikum Bismillah Kiryana Store!\n"
        "Lagta hai aap ka yeh stock jald khatam ho jayega:\n"
        "Tapal Danedar 190g (48 pcs)\n"
        "Is baar Tapal Danedar 190g pe Rs 20 per piece discount hai, aap ke Rs 960 bachenge.\n"
        "Total: Rs 13,440\n"
        'Order karna ho to bas "haan" likh dein, hum bhej denge.')
    trace = sink.saved[0]
    assert trace.action == "send_reminder" and str(trace.id) == decision.trace_id
    assert trace.rules_fired[:2] == ["reorder_pattern:21:4x:7d", "reorder_due:21:2026-12-01"]
    # Product 40 was due too but no longer exists: the trace records the skip, the message leaves it out.
    assert "skip:40:unknown" in trace.rules_fired and "list_price:21" in trace.rules_fired
    assert "nahi mili" not in decision.explanation
    assert trace.inputs["purchases"]["21"][-1] == {"on": "2026-11-24", "qty": 48}
    assert trace.outcome["reminder"][0]["next_due_on"] == "2026-12-01"


def test_no_reminder_when_already_reminded_or_nothing_is_due():
    engine, sink = reminder_engine(reminded={(21, date(2026, 12, 1))})
    assert engine.plan_reminder(SHOP) is None
    engine, sink = reminder_engine(clock=NOW - timedelta(days=5))  # 26 Nov: nothing due yet
    assert engine.plan_reminder(SHOP) is None
    assert sink.saved == []


def test_no_reminder_for_products_that_cannot_be_ordered():
    engine, sink = reminder_engine(tea=product(id=21, name="Tapal Danedar 190g", stock=0))
    assert engine.plan_reminder(SHOP) is None
    assert sink.saved == []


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
    assert decision.explanation.startswith("Can't change the rate yet, but this is today's best price.")


def test_nothing_to_price_asks_what_they_need():
    engine, store, _ = make_engine()
    decision = engine.decide(Intent(type="price_query", language=Language.roman_ur, raw_text="rate list bhejo"), SHOP)
    assert decision.items == [] and decision.price == 0
    assert decision.explanation == "Bataiye kya chahiye? Item ka naam aur kitne chahiye, bas yeh likh dein."
