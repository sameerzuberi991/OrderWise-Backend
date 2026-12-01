"""The intent and reply prompts and schemas (data only)."""
import re
from decimal import Decimal

from app.contracts import IntentType, Language
from app.messaging.prompts import (INTENT_SCHEMA, REPLY_SCHEMA, REPLY_SYSTEM, STAGE_NOTES, intent_user_message,
                                  reply_user_message)
from app.messaging.types import UNITS, PriceFact, ReplyFacts, Stage


def test_the_schema_offers_exactly_the_shared_intent_types_languages_and_units():
    properties = INTENT_SCHEMA["properties"]
    assert properties["type"]["enum"] == [t.value for t in IntentType]
    assert properties["language"]["enum"] == [lang.value for lang in Language]
    assert properties["items"]["items"]["properties"]["unit"]["enum"] == [*UNITS, None]


def test_the_schema_keeps_to_strict_mode_rules():
    """Strict structured output needs every property required and no extras, at every level."""
    def check(node):
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
        for child in node.get("properties", {}).values():
            check(child)
        if "items" in node:
            check(node["items"])
    check(INTENT_SCHEMA)


def test_the_user_message_names_the_stage_and_fences_the_text():
    assert set(STAGE_NOTES) == set(Stage)
    message = intent_user_message("haan", Stage.awaiting_confirm)
    assert "awaiting_confirm" in message and STAGE_NOTES[Stage.awaiting_confirm] in message
    assert "<<<\nhaan\n>>>" in message


# ---------------------------------------------------------------- short replies
def test_the_reply_schema_keeps_to_strict_mode_rules():
    assert REPLY_SCHEMA["additionalProperties"] is False and REPLY_SCHEMA["required"] == ["reply"]


def test_the_reply_prompt_itself_holds_no_numbers_but_the_menus_1_and_the_example_2():
    """Every number the model was shown may appear in its reply, so the prompt must not
    carry example prices or amounts that could pass the guard as facts."""
    assert set(re.findall(r"\d+", REPLY_SYSTEM)) == {"1", "2"}


def test_the_reply_message_shows_the_facts_with_money_as_the_reply_should_write_it():
    facts = ReplyFacts(shop="Al-Madina Store", khata_balance=Decimal("12500.00"), prices=[
        PriceFact(product="Surf Excel 1kg", per_piece=Decimal(741), list_per_piece=Decimal(780), pack_size=12,
                  per_carton=Decimal(8892))])
    message = reply_user_message(IntentType.price_query, Language.roman_ur, facts, "surf ka rate?")
    assert "Message type: price_query\nReply language: roman_ur\n" in message
    assert ('"rates": [{"product": "Surf Excel 1kg", "per_piece": "Rs 741", "list_per_piece": "Rs 780", '
            '"pack_size": 12, "per_carton": "Rs 8,892"}]') in message
    assert '"khata_balance": "Rs 12,500"' in message
    assert message.endswith("<<<\nsurf ka rate?\n>>>")
