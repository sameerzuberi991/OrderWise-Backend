"""app.messaging.outreach: messages we start (reminders, offers) go into the shop's
in-app chat, and a reminder's quote can be confirmed with "haan" like any other."""
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from app import models as m
from app.contracts import Intent, IntentItem, IntentType
from app.engine import decide
from app.identity import retailer_context
from app.messaging import repository
from app.messaging.outreach import send_proactive
from app.messaging.service import handle_inbound
from app.messaging.session import load_session, save_session
from app.messaging.types import ConversationState, InboundMessage, Stage

PHONE = "923001111111"


def shop(db):
    return db.scalar(select(m.Retailer).where(m.Retailer.phone == PHONE))


def test_the_message_goes_to_the_shops_login(db, outbox):
    retailer = shop(db)
    assert send_proactive(db, retailer, "Surf Excel par 10% off!").ok
    user = repository.user_for_retailer(db, retailer.id)
    assert [(msg["user_id"], msg["text"]) for msg in outbox] == [(user.id, "Surf Excel par 10% off!")]


def test_a_shop_without_a_login_gets_nothing(db, outbox):
    loginless = m.Retailer(name="New Shop", phone="923009990000", area="Saddar")
    db.add(loginless)
    db.commit()
    assert send_proactive(db, loginless, "hi") is None
    assert outbox == []


# ---------------------------------------------------------------- a reminder the shop confirms with "haan"
def _reminder(db):
    retailer = shop(db)
    surf = db.scalar(select(m.Product).where(m.Product.sku == "SE-DTG-1KG"))
    intent = Intent(type=IntentType.reorder, raw_text="(reorder reminder)",
                    items=[IntentItem(product_id=surf.id, qty=Decimal(24), unit="piece")])
    return retailer, decide(intent, retailer_context(retailer, db), db)


def test_haan_to_a_reminder_places_the_quoted_order(db):
    retailer, decision = _reminder(db)
    user = repository.user_for_retailer(db, retailer.id)
    orders_before = db.scalar(select(m.Order.id).order_by(m.Order.id.desc()).limit(1))
    assert send_proactive(db, retailer, "Aap ka Surf Excel khatam hone wala hai. 24 piece bhej dein?",
                          decision=decision).ok
    state = load_session(user.id)
    assert (state.stage, state.pending_decision) == (Stage.awaiting_confirm, decision)

    handle_inbound(db, InboundMessage(message_id="msg-haan-1", user_id=user.id, text="haan",
                                      ts=datetime.now(timezone.utc)))
    order = db.scalar(select(m.Order).order_by(m.Order.id.desc()).limit(1))
    assert order.id != orders_before and order.source == "whatsapp"   # unchanged until the team revisits G8
    assert [(item.quantity, item.product.sku) for item in order.items] == [(24, "SE-DTG-1KG")]
    assert load_session(user.id).stage is Stage.idle


def test_a_reminder_does_not_interrupt_an_open_question(db):
    retailer, decision = _reminder(db)
    user = repository.user_for_retailer(db, retailer.id)
    save_session(user.id, ConversationState(stage=Stage.awaiting_clarify))
    assert send_proactive(db, retailer, "reminder", decision=decision).ok
    state = load_session(user.id)
    assert (state.stage, state.pending_decision) == (Stage.awaiting_clarify, None)
