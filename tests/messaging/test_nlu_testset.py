"""The labelled NLU test set (scripts/nlu_testset.jsonl) stays well-formed, and the
evaluator (scripts/nlu_eval.py) scores correctly. Accuracy itself is measured by
running the evaluator, not here: tests never call a model."""
import re
from collections import Counter

import pytest

from app.contracts import IntentType, Language
from app.seed import PRODUCTS
from app.messaging import service
from app.messaging.types import UNITS, Stage
from scripts.nlu_eval import load_cases, run, score_case, summarise

CASES = load_cases()
SKUS = {sku for _, sku, *_ in PRODUCTS}
URDU, LATIN = re.compile(r"[؀-ۿ]"), re.compile(r"[a-z]", re.IGNORECASE)


def test_about_150_messages_with_unique_ids():
    assert len(CASES) >= 150
    assert len({c["id"] for c in CASES}) == len(CASES)


def test_every_language_and_every_intent_type_is_covered():
    languages = Counter(c["language"] for c in CASES)
    assert all(languages[lang.value] >= 15 for lang in Language), languages
    types = Counter(c["type"] for c in CASES)
    assert set(types) == {t.value for t in IntentType}, types


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_each_label_is_valid(case):
    assert case["text"].strip()
    IntentType(case["type"])
    Stage(case.get("stage", "idle"))
    if case["type"] in ("confirm", "cancel"):
        assert case.get("stage") == "awaiting_confirm", "confirm and cancel only exist while a quote waits"
    if case["items"]:
        assert IntentType(case["type"]) in service.ITEM_TYPES
    for item in case["items"]:
        assert item["sku"] in SKUS
        assert item["unit"] in (*UNITS, None)
        assert item["qty"] is None or item["qty"] > 0


@pytest.mark.parametrize("case", [c for c in CASES if c["language"]], ids=lambda c: c["id"])
def test_each_language_label_follows_the_script_rule(case):
    """The rule decided on 30 Nov 2026: ur is Urdu script (English brand names allowed),
    roman_ur and en are Latin letters only, mixed is both."""
    has_urdu, has_latin = bool(URDU.search(case["text"])), bool(LATIN.search(case["text"]))
    if case["language"] in ("en", "roman_ur"):
        assert has_latin and not has_urdu
    elif case["language"] == "mixed":
        assert has_urdu and has_latin
    else:
        assert has_urdu


# ---------------------------------------------------------------- the evaluator
ORDER = {"id": "x", "text": "2 carton surf", "type": "order", "language": "roman_ur",
         "items": [{"sku": "SE-DTG-1KG", "qty": 2, "unit": "carton"}]}


def test_a_right_answer_scores_on_all_three():
    score = score_case(ORDER, "order", "roman_ur", [("SE-DTG-1KG", 2.0, "carton")])
    assert (score["intent"], score["language"], score["items"]) == (True, True, True)


@pytest.mark.parametrize("lines", [[("SE-DTG-1KG", 2, "peti")], [("NF-KET-800", 2, "carton")], [],
                                   [("SE-DTG-1KG", 2, "carton"), ("NF-KET-800", 1, "carton")]],
                         ids=["wrong-unit", "wrong-product", "missing", "extra-line"])
def test_items_must_match_exactly(lines):
    assert score_case(ORDER, "order", "roman_ur", lines)["items"] is False


def test_without_product_matching_only_amounts_are_compared():
    assert score_case(ORDER, "order", "roman_ur", [(None, 2, "carton")])["items"] is True


def test_messages_without_items_or_language_are_not_scored_on_them():
    score = score_case({"type": "reorder", "language": None, "items": []}, "reorder", "en", [])
    assert (score["intent"], score["language"], score["items"]) == (True, None, None)


def test_the_evaluator_runs_the_agents_own_understanding(db):
    """End to end with the rules (tests never call Groq) and the stand-in embedding model."""
    service.refresh_aliases(db)
    picked = [c for c in CASES if c["id"] in ("ru-01", "ru-54", "ru-66", "menu-01")]
    results = run(picked, db)
    by_id = {r["id"]: r for r in results}
    assert by_id["ru-01"]["got"]["type"] == "order" and by_id["ru-01"]["got"]["items"][0]["qty"] == 2.0
    assert by_id["ru-54"]["got"]["type"] == "confirm"      # "haan" while a quote waits
    assert by_id["ru-66"]["got"]["type"] == "other"        # "haan" with nothing waiting
    assert by_id["menu-01"]["got"]["type"] == "reorder"    # a bare 1 after the menu
    summary = summarise(results)
    assert summary["all"]["n"] == 4 and summary["all"]["intent"]["of"] == 4
