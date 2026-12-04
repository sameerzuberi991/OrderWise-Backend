"""Rehearses demo part 1 (7 Dec 2026, docs/demo-part1.md): a retailer orders on
the app's chat in mixed Urdu and English. Runs the script through simulate(), the path
the web simulator (the demo backup) uses, on the seed data. Tests never call Groq,
so this is the rules fallback: if Groq is down on the day, this is what happens."""
import re

import pytest
from sqlalchemy import func, select

from app.models import Order
from app.messaging import sender
from app.messaging.service import refresh_aliases, simulate
from app.messaging.types import Stage

SHOP = "923001111111"   # the seeded demo retailer: Bismillah Kiryana Store
QUOTE = ("Aap ka order:\n1. Surf Excel 1kg: 24 piece × Rs 780 = Rs 18,720\n"
         "2. Dalda Cooking Oil 1L: 12 piece × Rs 620 = Rs 7,440\nTotal: *Rs 26,160*")


@pytest.fixture()
def shop(db):
    refresh_aliases(db)
    return db


def say(db, text):
    return simulate(db, SHOP, text)


def latest_order(db):
    db.expire_all()
    return db.scalar(select(Order).order_by(Order.id.desc()).limit(1))


def test_demo_part_1_the_main_path(shop):
    greeting = say(shop, "AOA bhai")
    assert greeting.replies and greeting.debug.stage is Stage.menu

    quote = say(shop, "Bhai 2 carton surf aur ek carton dalda chahiye, jaldi bhej dena")
    assert quote.replies[0].startswith(QUOTE)
    assert (quote.debug.language.value, quote.debug.stage) == ("roman_ur", Stage.awaiting_confirm)

    before = shop.scalar(select(func.max(Order.id)))
    placed = say(shop, "haan")
    order = latest_order(shop)
    assert order.id != before and order.source == "whatsapp"
    assert placed.replies == [f"✅ Order #{order.id} confirm ho gaya. Total: *Rs 26,160*."]

    khata = say(shop, "میرا کھاتہ کتنا ہے؟")
    assert khata.debug.language.value == "ur" and re.search(r"[؀-ۿ]", khata.replies[0])

    again = say(shop, "wohi pichla order bhej do")
    assert again.replies[0].startswith(QUOTE) and again.debug.stage is Stage.awaiting_confirm

    cancelled = say(shop, "nahi")
    assert cancelled.replies == ["Theek hai, order cancel kar diya."]
    assert latest_order(shop).id == order.id   # nothing new was ordered
    assert sender.outbox == []                 # the simulator writes nothing into the chat


def test_demo_part_1_asking_back_when_the_product_is_unclear(shop):
    asked = say(shop, "2 carton masala chahiye")
    assert asked.debug.stage is Stage.awaiting_clarify and asked.debug.ask.kind == "which_product"
    assert "1." in asked.replies[0] and "2." in asked.replies[0]

    quoted = say(shop, "1")
    assert quoted.debug.stage is Stage.awaiting_confirm and quoted.replies[0].startswith("Aap ka order:")
