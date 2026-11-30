"""The agent's questions and replies, in the retailer's own language. Pure."""
from decimal import Decimal

import pytest

from app.contracts import AppliedOffer, Decision, DecisionAction, DecisionItem, IntentType, Language
from app.whatsapp.replies import (ask_text, fallback_reply, money, price_line, receipt_text, render_reply,
                                  reply_language)
from app.whatsapp.types import Ask, PlacedLine, PlacedOrder, PriceFact, ProductMatch, ReplyFacts

OPTIONS = [ProductMatch(product_id=1, name="Surf Excel 1kg", score=0.88),
           ProductMatch(product_id=2, name="Surf Excel 500g", score=0.87)]


def test_mixed_is_answered_in_roman_urdu_and_everything_else_in_its_own_language():
    assert reply_language(Language.mixed) is Language.roman_ur
    assert [reply_language(lang) for lang in (Language.en, Language.roman_ur, Language.ur)] == [
        Language.en, Language.roman_ur, Language.ur]


def test_which_product_numbers_the_options_in_the_retailers_language():
    ask = Ask(kind="which_product", item_index=0, query="surf", options=OPTIONS)
    texts = {lang: ask_text(ask, lang) for lang in Language}
    for text in texts.values():
        assert '"surf"' in text and "1. Surf Excel 1kg\n2. Surf Excel 500g" in text
    assert "which one" in texts[Language.en]
    assert "kaun sa" in texts[Language.roman_ur] and texts[Language.mixed] == texts[Language.roman_ur]
    assert "کون سا" in texts[Language.ur]


def test_with_no_options_the_product_was_not_found():
    ask = Ask(kind="which_product", item_index=0, query="cement")
    assert ask_text(ask, Language.roman_ur) == 'Maaf kijiye, "cement" nahi mila. Product ka naam dobara likhein.'
    assert "couldn't find" in ask_text(ask, Language.en)


def test_the_pack_size_question_names_the_product_and_unit():
    ask = Ask(kind="pack_size", item_index=0, query="sharbat", product_name="Rose Syrup 800ml", unit="peti")
    assert ask_text(ask, Language.en) == "How many pieces are in one peti of Rose Syrup 800ml? Reply with the number."
    assert ask_text(ask, Language.roman_ur) == "Rose Syrup 800ml ke ek peti mein kitne piece hain? Sirf number likh dein."
    assert "پیٹی" in ask_text(ask, Language.ur) and "Rose Syrup 800ml" in ask_text(ask, Language.ur)


def test_the_pieces_question():
    ask = Ask(kind="pieces", item_index=0, query="surf", product_name="Surf Excel 1kg")
    assert ask_text(ask, Language.en) == "How many pieces of Surf Excel 1kg do you want? Reply with the number."
    assert ask_text(ask, Language.roman_ur) == "Surf Excel 1kg ke kitne piece chahiye? Sirf number likh dein."


def test_the_cartons_question_states_the_carton_size_when_known():
    ask = Ask(kind="cartons", item_index=0, query="surf", product_name="Surf Excel 1kg", unit="carton", pack_size=12)
    assert ask_text(ask, Language.en) == ("Surf Excel 1kg: one carton has 12 pieces. How many cartons do you want? "
                                          "Reply with the number.")
    assert ask_text(ask, Language.roman_ur) == ("Surf Excel 1kg: ek carton mein 12 piece hain. Kitne carton chahiye? "
                                                "Sirf number likh dein.")
    assert "12" in ask_text(ask, Language.ur) and "کارٹن" in ask_text(ask, Language.ur)


def test_the_cartons_question_without_a_known_size_only_asks_how_many():
    ask = Ask(kind="cartons", item_index=0, query="sharbat", product_name="Rose Syrup 800ml", unit="peti")
    assert ask_text(ask, Language.en) == "How many petis of Rose Syrup 800ml do you want? Reply with the number."
    assert ask_text(ask, Language.roman_ur) == "Rose Syrup 800ml ke kitne peti chahiye? Sirf number likh dein."


def test_messages_we_cannot_read_get_a_follow_up_question():
    from app.whatsapp.replies import follow_up_text
    assert follow_up_text("audio", Language.ur).startswith("معذرت، ہم ابھی وائس نوٹ")
    assert follow_up_text("image", Language.mixed) == follow_up_text("image", Language.roman_ur)
    assert follow_up_text("sticker", None).startswith("Thanks! We can only read typed messages")
    for kind in ("audio", "image"):
        assert follow_up_text(kind, Language.en).endswith("for example: 2 carton surf excel")


def test_unknown_numbers_are_answered_in_english():
    from app.whatsapp.replies import NOT_REGISTERED
    assert NOT_REGISTERED == "Sorry, this number is not registered with this distributor."


# ---------------------------------------------------------------- render_reply: the priced quote (F1 step 8)
def item(qty=24, price=780, net=780, product_id=20, name="Surf Excel 1kg") -> DecisionItem:
    return DecisionItem(product_id=product_id, name=name, qty=Decimal(qty), unit_price=Decimal(price),
                        net_unit_price=Decimal(net), line_total=Decimal(net) * qty)


def decision(*items, offers=(), explanation="[fake] Priced at today's list price.") -> Decision:
    return Decision(action=DecisionAction.assist_order, items=list(items), applied_offers=list(offers),
                    price=sum((i.line_total for i in items), Decimal(0)) - sum((o.discount_amount for o in offers),
                                                                               Decimal(0)),
                    explanation=explanation, trace_id="t1")


def test_the_quote_lists_each_line_the_total_and_how_to_confirm_in_english():
    assert render_reply(decision(item(), item(72, 130, 130, 9, "Lifebuoy Soap 115g")), Language.en) == (
        "Your order:\n1. Surf Excel 1kg: 24 pcs × Rs 780 = Rs 18,720\n"
        "2. Lifebuoy Soap 115g: 72 pcs × Rs 130 = Rs 9,360\nTotal: *Rs 28,080*\n\n"
        "Reply *yes* to confirm, or *no* to cancel.")


def test_an_offer_strikes_through_the_list_price_and_the_engines_explanation_is_shown():
    text = render_reply(decision(item(net=741), offers=[AppliedOffer(offer_id=1, name="Eid", discount_amount=100)],
                                 explanation="Eid offer: 5% off Surf Excel."), Language.roman_ur)
    assert "1. Surf Excel 1kg: 24 piece × ~Rs 780~ Rs 741 = Rs 17,784" in text
    assert "Offer: Eid (-Rs 100)\nTotal: *Rs 17,684*\n\nEid offer: 5% off Surf Excel.\n\n" in text
    assert text.endswith("Confirm karne ke liye *haan* likhein, cancel ke liye *nahi*.")


def test_the_stand_in_engines_explanation_is_not_shown_to_retailers():
    assert "[fake]" not in render_reply(decision(item()), Language.en)


def test_the_quote_in_urdu_keeps_product_names_and_rupees_as_they_are():
    text = render_reply(decision(item()), Language.ur)
    assert text.startswith("آپ کا آرڈر:\n1. Surf Excel 1kg: 24 پیس × Rs 780 = Rs 18,720\nکل: *Rs 18,720*")
    assert text.endswith("تصدیق کے لیے *ہاں* لکھیں، منسوخ کرنے کے لیے *نہیں*۔")


def test_paisa_are_shown_only_when_there_are_some():
    assert money(Decimal("18720.00")) == "Rs 18,720" and money(Decimal("99.5")) == "Rs 99.50"


# ---------------------------------------------------------------- receipt_text: after "haan"
def test_a_receipt_with_nothing_changed_is_one_line():
    placed = PlacedOrder(order_id=7, total=Decimal(18720), lines=[
        PlacedLine(name="Surf Excel 1kg", quoted_qty=24, quoted_price=Decimal(780), qty=24, price=Decimal(780))])
    assert receipt_text(placed, Language.en) == "✅ Order #7 confirmed. Total: *Rs 18,720*."


def test_a_receipt_lists_every_change_in_urdu():
    placed = PlacedOrder(order_id=7, total=Decimal(15600), lines=[
        PlacedLine(name="Surf Excel 1kg", quoted_qty=24, quoted_price=Decimal(741), qty=20, price=Decimal(780)),
        PlacedLine(name="Rose Syrup 800ml", quoted_qty=6, quoted_price=Decimal(350), reason="no longer sold")])
    assert receipt_text(placed, Language.ur) == (
        "✅ آرڈر #7 کنفرم ہو گیا۔ کل: *Rs 15,600*۔\nقیمت نامے سے تبدیلیاں:\n"
        "• Surf Excel 1kg: 24 کی جگہ 20 پیس (اسٹاک میں اتنا ہی ہے)\n"
        "• Surf Excel 1kg: ریٹ Rs 780 فی پیس لگا (Rs 741 بتایا تھا)\n"
        "• Rose Syrup 800ml: شامل نہیں کیا (اب دستیاب نہیں)")


# ---------------------------------------------------------------- fallback_reply: when Groq's reply can't be used
SHOP = "Al-Madina Store"
SURF = PriceFact(product="Surf Excel 1kg", per_piece=Decimal(780), pack_size=12, per_carton=Decimal(9360))


@pytest.mark.parametrize("balance, text", [
    (Decimal("12500.00"), "Al-Madina Store, your khata balance is *Rs 12,500* (amount due)."),
    (Decimal(0), "Al-Madina Store, your khata is clear: nothing is due."),
    (Decimal(-2000), "Al-Madina Store, nothing is due: you have *Rs 2,000* in advance."),
    (None, "Sorry, your khata can't be shown right now."),
])
def test_the_khata_reply_follows_the_sign_of_the_balance(balance, text):
    assert fallback_reply(IntentType.khata_query, ReplyFacts(shop=SHOP, khata_balance=balance), Language.en) == text


def test_rates_are_listed_and_a_price_question_naming_nothing_asks_which():
    facts = ReplyFacts(shop=SHOP, prices=[SURF])
    assert fallback_reply(IntentType.price_query, facts, Language.roman_ur) == (
        "Aaj ke rate:\nSurf Excel 1kg: Rs 780 fi piece, 12 piece ka carton Rs 9,360")
    assert fallback_reply(IntentType.price_query, ReplyFacts(shop=SHOP), Language.en).startswith(
        "Which product's rate do you need?")


def test_haggling_is_declined_politely_with_the_rate():
    assert fallback_reply(IntentType.negotiate, ReplyFacts(shop=SHOP, prices=[SURF]), Language.en) == (
        "Sorry, rates can't be lowered over chat yet.\nSurf Excel 1kg: Rs 780 a piece, Rs 9,360 for a carton of 12")


@pytest.mark.parametrize("kind, opening", [(IntentType.greeting, "Assalam o alaikum Al-Madina Store!"),
                                           (IntentType.other, "Maaf kijiye, samajh nahi aaya.")])
def test_greetings_and_messages_not_understood_get_the_menu(kind, opening):
    text = fallback_reply(kind, ReplyFacts(shop=SHOP), Language.mixed)
    assert text.startswith(opening + " Order ke liye items likhein")
    assert "*1* likhein" in text and "*khata*" in text


def test_a_price_line_gives_the_total_for_an_amount_asked_about():
    asked = SURF.model_copy(update={"pieces": 24, "total": Decimal(18720)})
    assert price_line(asked, Language.ur) == ("Surf Excel 1kg: Rs 780 فی پیس، 12 پیس کا کارٹن Rs 9,360 "
                                              "(24 پیس: Rs 18,720)")
