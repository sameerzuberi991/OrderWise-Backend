"""app.whatsapp.templates: the definitions Meta reviews must be ones Meta accepts, and
what we send must match what was approved."""
import re
from decimal import Decimal

import pytest

from app.contracts import Decision, DecisionAction, DecisionItem, Language, Template
from app.whatsapp import templates
from app.whatsapp.templates import LANGUAGES, TEMPLATES, check, submission, template_language

PLACEHOLDER = re.compile(r"\{\{(\d+)\}\}")


@pytest.mark.parametrize("name", sorted(TEMPLATES))
def test_each_template_is_defined_in_english_and_urdu(name):
    assert set(TEMPLATES[name].body) == set(LANGUAGES)


@pytest.mark.parametrize("name,language", [(n, lang) for n in sorted(TEMPLATES) for lang in LANGUAGES])
def test_each_body_is_one_meta_will_accept(name, language):
    spec = TEMPLATES[name]
    body = spec.body[language]
    numbers = [int(n) for n in PLACEHOLDER.findall(body)]
    assert numbers == list(range(1, len(spec.params) + 1)), "each {{n}} once, in order, none skipped"
    assert len(spec.example) == len(spec.params)
    assert not body.lstrip().startswith("{{") and not body.rstrip().endswith("}}")
    assert len(body) <= 1024 and "\n" not in body
    assert re.fullmatch(r"[a-z0-9_]+", spec.name) and spec.category in ("UTILITY", "MARKETING")


def test_urdu_bodies_are_in_urdu_script():
    for spec in TEMPLATES.values():
        assert re.search(r"[؀-ۿ]", spec.body["ur"]), spec.name


def test_the_submission_carries_the_body_and_its_example_values():
    assert submission(templates.OFFER, "ur") == {
        "name": "offer", "language": "ur", "category": "MARKETING",
        "components": [{"type": "BODY", "text": templates.OFFER.body["ur"],
                        "example": {"body_text": [list(templates.OFFER.example)]}}]}


@pytest.mark.parametrize("template,problem", [
    (Template(name="reminder", language="en", params=["a", "b", "c"]), "unknown template"),
    (Template(name="offer", language="fr", params=["a", "b", "c"]), "no 'fr' version"),
    (Template(name="offer", language="en", params=["a", "b"]), "takes 3 parameters"),
    (Template(name="offer", language="en", params=["a", " ", "c"]), "needs a value"),
])
def test_check_refuses_what_meta_would_refuse(template, problem):
    with pytest.raises(ValueError, match=problem):
        check(template)


def test_the_reorder_reminder_states_the_engines_quote_in_pieces():
    decision = Decision(action=DecisionAction.send_reminder, price=Decimal(49440), explanation="", trace_id="t", items=[
        DecisionItem(product_id=20, name="Surf Excel 1kg", qty=Decimal(24), unit_price=Decimal(780),
                     net_unit_price=Decimal(780), line_total=Decimal(18720)),
        DecisionItem(product_id=10, name="Lipton Yellow Label 190g", qty=Decimal(48), unit_price=Decimal(640),
                     net_unit_price=Decimal(640), line_total=Decimal(30720))])
    assert templates.reorder_reminder("Bismillah Kiryana Store", decision, "en").params == [
        "Bismillah Kiryana Store", "Surf Excel 1kg: 24 pcs, Lipton Yellow Label 190g: 48 pcs", "Rs 49,440"]
    assert templates.reorder_reminder("Bismillah Kiryana Store", decision, "ur").params[1] == (
        "Surf Excel 1kg: 24 پیس, Lipton Yellow Label 190g: 48 پیس")


def test_english_writers_get_english_templates_everyone_else_urdu():
    assert template_language(Language.en) == "en"
    assert {template_language(lang) for lang in (Language.ur, Language.roman_ur, Language.mixed, None)} == {"ur"}
