"""app.whatsapp.outreach: messages we start (decision G9). Opt-in gates them, the
24-hour window picks free text or a template, and a reminder's quote can be
confirmed with "haan" like any other."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import models as m
from app.contracts import Intent, IntentItem, IntentType, Language, SendResult, Template
from app.engine import decide
from app.identity import retailer_context
from app.whatsapp import outreach, sender, templates
from app.whatsapp.outreach import send_proactive
from app.whatsapp.service import handle_inbound
from app.whatsapp.session import load_session, save_session
from app.whatsapp.types import ConversationState, InboundMessage, Stage

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
PHONE = "923001111111"
OFFER = Template(name="offer", language="ur", params=["Bismillah Kiryana Store", "Surf Excel 1kg", "10% off"])


def shop(opted_in=NOW - timedelta(days=30)):
    return SimpleNamespace(phone=PHONE, whatsapp_opt_in_at=opted_in)


def wrote_to_us(ago: timedelta, **fields):
    save_session(PHONE, ConversationState(last_inbound_at=NOW - ago, **fields))


def test_a_shop_that_has_not_opted_in_gets_nothing():
    assert send_proactive(shop(opted_in=None), OFFER, text="hi", now=NOW) is None
    assert send_proactive(shop(opted_in=NOW + timedelta(days=1)), OFFER, now=NOW) is None
    assert sender.outbox == []


def test_a_shop_that_never_wrote_gets_the_template():
    result = send_proactive(shop(), OFFER, text="Offer!", now=NOW)
    assert result.ok
    assert [(msg["text"], msg["template"]["name"]) for msg in sender.outbox] == [(None, "offer")]


def test_inside_the_24_hours_free_text_goes_instead():
    wrote_to_us(timedelta(hours=3))
    send_proactive(shop(), OFFER, text="Surf Excel par 10% off!", now=NOW)
    assert [msg["text"] for msg in sender.outbox] == ["Surf Excel par 10% off!"]


def test_close_to_the_end_of_the_window_the_template_is_safer():
    wrote_to_us(timedelta(hours=23, minutes=50))
    send_proactive(shop(), OFFER, text="Surf Excel par 10% off!", now=NOW)
    assert sender.outbox[0]["template"]["name"] == "offer"


def test_without_text_it_is_always_the_template():
    wrote_to_us(timedelta(minutes=5))
    send_proactive(shop(), OFFER, now=NOW)
    assert sender.outbox[0]["template"]["name"] == "offer"


def test_free_text_that_meta_refuses_is_sent_again_as_the_template(monkeypatch):
    wrote_to_us(timedelta(hours=1))
    sent = []

    def fake_send(phone, text=None, template=None):
        sent.append("text" if text is not None else template.name)
        return SendResult(ok=template is not None, provider="meta", error=None if template else "131047: window")
    monkeypatch.setattr(outreach, "send_message", fake_send)
    assert send_proactive(shop(), OFFER, text="hi", now=NOW).ok
    assert sent == ["text", "offer"]


def test_a_template_that_does_not_match_its_definition_is_a_bug_not_a_send():
    with pytest.raises(ValueError):
        send_proactive(shop(), Template(name="offer", language="ur", params=["only one"]), now=NOW)
    assert sender.outbox == []


def test_the_template_language_follows_the_conversation():
    assert outreach.preferred_template_language(PHONE) == "ur"   # never wrote: Urdu
    wrote_to_us(timedelta(hours=1), language=Language.en)
    assert outreach.preferred_template_language(PHONE) == "en"


# ---------------------------------------------------------------- a reminder the shop confirms with "haan"
def _reminder(db):
    retailer = db.scalar(select(m.Retailer).where(m.Retailer.phone == PHONE))
    surf = db.scalar(select(m.Product).where(m.Product.sku == "SE-DTG-1KG"))
    intent = Intent(type=IntentType.reorder, raw_text="(reorder reminder)",
                    items=[IntentItem(product_id=surf.id, qty=Decimal(24), unit="piece")])
    decision = decide(intent, retailer_context(retailer, db), db)
    return retailer, decision, templates.reorder_reminder(retailer.name, decision, "ur")


def test_haan_to_a_reminder_places_the_quoted_order(db):
    retailer, decision, template = _reminder(db)
    orders_before = db.scalar(select(m.Order.id).order_by(m.Order.id.desc()).limit(1))
    assert send_proactive(retailer, template, decision=decision).ok
    state = load_session(PHONE)
    assert (state.stage, state.pending_decision, state.language) == (Stage.awaiting_confirm, decision, Language.ur)

    handle_inbound(db, InboundMessage(wamid="wamid.HAAN", from_phone=PHONE, text="haan",
                                      ts=datetime.now(timezone.utc)))
    order = db.scalar(select(m.Order).order_by(m.Order.id.desc()).limit(1))
    assert order.id != orders_before and order.source == "whatsapp"
    assert [(item.quantity, item.product.sku) for item in order.items] == [(24, "SE-DTG-1KG")]
    assert load_session(PHONE).stage is Stage.idle


def test_a_reminder_does_not_interrupt_an_open_question(db):
    retailer, decision, template = _reminder(db)
    save_session(PHONE, ConversationState(stage=Stage.awaiting_clarify))
    assert send_proactive(retailer, template, decision=decision).ok
    state = load_session(PHONE)
    assert (state.stage, state.pending_decision) == (Stage.awaiting_clarify, None)
