"""The agent's questions, in the retailer's own language. Pure."""
from app.contracts import Language
from app.whatsapp.replies import ask_text, reply_language
from app.whatsapp.types import Ask, ProductMatch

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
