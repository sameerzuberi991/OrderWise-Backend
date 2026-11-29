import json
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.contracts import (Decision, DecisionAction, DecisionTrace, Intent, IntentItem, IntentType,
                           RetailerContext, Template, TraceKind)
from app.engine import decide
from app.identity import normalise_phone, retailer_context, retailer_for_phone
from app.traces import get_trace, record_trace
from app.whatsapp import send_message
from app.whatsapp.sender import outbox

RETAILER = RetailerContext(retailer_id=1, phone="923001111111", name="Bismillah Kiryana Store", area="Saddar")


def test_intent_item_needs_a_product_or_the_retailers_words():
    IntentItem(product_id=3, qty=2)
    IntentItem(query="chai patti", qty=1, unit="peti")
    with pytest.raises(ValidationError):
        IntentItem(qty=2)


def test_intent_parses_from_json():
    intent = Intent.model_validate({"type": "order", "language": "roman_ur", "raw_text": "2 peti chai bhej do",
                                    "items": [{"query": "chai", "qty": 2, "unit": "peti"}]})
    assert intent.type is IntentType.order
    assert intent.items[0].qty == Decimal(2)


def _ketchup(db):
    from sqlalchemy import select

    from app.models import Product
    return db.scalar(select(Product).where(Product.sku == "NF-KET-800"))


def test_fake_decide_prices_from_the_database_in_the_agreed_shape(db):
    ketchup = _ketchup(db)
    d = decide(Intent(type="order", raw_text="2 ketchup", items=[IntentItem(product_id=ketchup.id, qty=2)]), RETAILER, db)
    assert isinstance(d, Decision) and d.action is DecisionAction.assist_order
    line = d.items[0]
    assert line.name == ketchup.name and line.unit_price == line.net_unit_price == ketchup.unit_price
    assert line.line_total == ketchup.unit_price * 2 == d.price
    assert d.trace_id and d.explanation
    unknown = decide(Intent(type="order", raw_text="x", items=[IntentItem(product_id=999999, qty=1)]), RETAILER, db)
    assert unknown.items == [] and unknown.price == 0


def test_confirm_and_cancel_are_intents():
    assert Intent(type="confirm", raw_text="haan").type is IntentType.confirm
    assert Intent(type="cancel", raw_text="nahi").type is IntentType.cancel


def test_money_is_a_plain_number_in_json(db):
    ketchup = _ketchup(db)
    decision = decide(Intent(type="order", raw_text="x", items=[IntentItem(product_id=ketchup.id, qty=2)]), RETAILER, db)
    data = json.loads(decision.model_dump_json())
    assert data["price"] == float(ketchup.unit_price * 2)
    assert data["items"][0]["qty"] == 2.0 and "net_unit_price" in data["items"][0]


def test_send_message_takes_text_or_template_never_both():
    outbox.clear()
    result = send_message("0300-1111111", text="Order confirmed")
    assert result.ok and result.provider == "fake"
    send_message("923001111111", template=Template(name="reorder_reminder", params=["Biryani Masala"]))
    assert [m["to"] for m in outbox] == ["923001111111", "923001111111"]
    assert outbox[1]["template"]["name"] == "reorder_reminder"
    with pytest.raises(ValueError):
        send_message("923001111111")
    with pytest.raises(ValueError):
        send_message("923001111111", text="hi", template=Template(name="x"))


def test_phone_formats_normalise_to_one_identity(db):
    for raw in ("923001111111", "+92 300 1111111", "0300-1111111", "00923001111111", "923001111111@s.whatsapp.net"):
        assert normalise_phone(raw) == "923001111111"
    retailer = retailer_for_phone(db, "0300 1111111")
    assert retailer.name == "Bismillah Kiryana Store"
    ctx = retailer_context(retailer, db)
    assert ctx.segment == "gold" and ctx.khata_balance > 0
    assert retailer_for_phone(db, "923009999999") is None


def test_trace_round_trip(db):
    trace_id = record_trace(db, DecisionTrace(
        kind=TraceKind.engine, action="suggest_discount", retailer_id=1,
        inputs={"basket": [{"product_id": 5, "qty": 10}]}, rules_fired=["offer:1"],
        outcome={"price": 5225}, explanation="5% off ketchup", model=None, latency_ms=12))
    saved = get_trace(db, trace_id)
    assert saved.id == trace_id
    assert saved.rules_fired == ["offer:1"]
    assert saved.inputs["basket"][0]["qty"] == 10
    assert saved.created_at is not None
