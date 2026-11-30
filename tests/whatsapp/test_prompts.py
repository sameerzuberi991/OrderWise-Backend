"""The intent prompt and schema (data only)."""
from app.contracts import IntentType, Language
from app.whatsapp.prompts import INTENT_SCHEMA, STAGE_NOTES, intent_user_message
from app.whatsapp.types import UNITS, Stage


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
