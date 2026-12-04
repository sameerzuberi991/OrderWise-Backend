"""menu_parse, the rules fallback. Pure: no Groq, database or Redis."""
from decimal import Decimal

import pytest

from app.contracts import IntentType, Language
from app.messaging.menu import ascii_digits, bare_number, menu_parse
from app.messaging.types import ConversationState, Stage

IDLE = ConversationState()
WAITING = ConversationState(stage=Stage.awaiting_confirm)
ON_MENU = ConversationState(stage=Stage.menu)


def lines(intent):
    return [(item.query, item.qty, item.unit) for item in intent.items]


# ---------------------------------------------------------------- order lines
@pytest.mark.parametrize("text, expected", [
    ("Bhai 2 carton surf excel 1kg chahiye, rate kya hai?", [("surf excel 1kg", Decimal(2), "carton")]),
    ("do peti coke 1.5 litre aur adha carton lux bhej do",
     [("coke 1.5 litre", Decimal(2), "peti"), ("lux", Decimal("0.5"), "carton")]),
    ("مجھے ۳ درجن انڈے چاہئیں", [("انڈے", Decimal(3), "dozen")]),
    ("۲ کارٹن سرف", [("سرف", Decimal(2), "carton")]),
    ("Please send 5 cartons of Nestle milk pack 1L", [("nestle milk pack 1l", Decimal(5), "carton")]),
    ("surf excel ke 2 carton", [("surf excel", Decimal(2), "carton")]),
    ("3 tapal danedar", [("tapal danedar", Decimal(3), None)]),
    ("tikka masala x 2", [("tikka masala", Decimal(2), None)]),
    ("2carton dalda", [("dalda", Decimal(2), "carton")]),
    ("dedh darjan ande", [("ande", Decimal("1.5"), "dozen")]),
    ("1 carton surf\n2 peti coke", [("surf", Decimal(1), "carton"), ("coke", Decimal(2), "peti")]),
    ("2 carton head & shoulders", [("head shoulders", Decimal(2), "carton")]),  # "&" inside a name
    ("2 carton surf aur rate bhi batao", [("surf", Decimal(2), "carton")]),     # "aur" before a question
])
def test_order_lines_are_read_with_quantity_and_unit(text, expected):
    intent = menu_parse(text, IDLE)
    assert intent.type is IntentType.order
    assert lines(intent) == expected
    assert intent.raw_text == text


@pytest.mark.parametrize("text", ["chaat masala 50g", "surf bhej do", "kya haal hai"])
def test_pack_sizes_and_verbs_are_not_quantities(text):
    # "50g" is part of the name and "do" in "bhej do" is the verb, as in the Node bot.
    assert menu_parse(text, IDLE).type is IntentType.other


def test_an_order_with_a_greeting_is_still_an_order():
    assert menu_parse("salam bhai 2 carton surf", IDLE).type is IntentType.order


# ---------------------------------------------------------------- confirm, cancel and the menu
@pytest.mark.parametrize("text", ["haan", "Haan ji", "theek hai", "ok kar do", "ہاں جی", "confirm"])
def test_yes_confirms_only_while_an_order_is_waiting(text):
    assert menu_parse(text, WAITING).type is IntentType.confirm
    assert menu_parse(text, IDLE).type is not IntentType.confirm


@pytest.mark.parametrize("text", ["nahi", "nahi rehne do", "cancel", "نہیں"])
def test_no_cancels_only_while_an_order_is_waiting(text):
    assert menu_parse(text, WAITING).type is IntentType.cancel
    assert menu_parse(text, IDLE).type is not IntentType.cancel


def test_yes_and_no_together_is_neither():
    assert menu_parse("haan nahi", WAITING).type is IntentType.other


def test_menu_option_1_reorders_only_on_the_menu():
    assert menu_parse("1", ON_MENU).type is IntentType.reorder
    assert menu_parse("1", IDLE).type is IntentType.other


# ---------------------------------------------------------------- the other intent types
@pytest.mark.parametrize("text, kind", [
    ("wohi pichla order dobara bhej do", IntentType.reorder),
    ("same as last time please", IntentType.reorder),
    ("mera khata kitna hai?", IntentType.khata_query),
    ("thora kam karo yaar, surf 600 ka lagao", IntentType.negotiate),
    ("AOA bhai", IntentType.greeting),
    ("Assalam o alaikum", IntentType.greeting),
])
def test_other_intent_types(text, kind):
    intent = menu_parse(text, IDLE)
    assert intent.type is kind
    assert intent.items == []


def test_a_price_question_names_the_product_without_a_quantity():
    intent = menu_parse("surf excel ka rate kya hai?", IDLE)
    assert intent.type is IntentType.price_query
    assert lines(intent) == [("surf excel", None, None)]


# ---------------------------------------------------------------- language
@pytest.mark.parametrize("text, language", [
    ("Bhai 2 carton surf excel 1kg chahiye, rate kya hai?", Language.roman_ur),
    ("Please send 5 cartons of Nestle milk", Language.en),
    ("Please send 2 cartons dettol soap, aur rate bhi batao", Language.roman_ur),   # code-switched: Roman Urdu
    ("مجھے ۳ درجن انڈے چاہئیں", Language.ur),
    ("مجھے 2 carton surf chahiye", Language.mixed),
])
def test_language_is_read_from_script_and_words(text, language):
    assert menu_parse(text, IDLE).language is language


# ---------------------------------------------------------------- answering a question with a number
@pytest.mark.parametrize("text, number", [("2", 2), (" #3 ", 3), ("۲", 2), ("12.", 12), ("1)", 1),
                                          ("2 carton", None), ("do", None), ("", None)])
def test_a_bare_number_reply(text, number):
    assert bare_number(text) == number


def test_urdu_and_arabic_digits_are_written_as_0_to_9():
    assert ascii_digits("۱۸۷۲۰ aur ١٢") == "18720 aur 12"
