"""The LLM explainer: rewords chat quotes, and falls back to the template whenever
the model fails or says anything the decision does not. No network: the model
chain is a stand-in function."""
from app.contracts import DecisionTrace, Language, TraceKind
from app.engine.explain import TemplateExplainer
from app.engine.ports import Explanation
from app.engine.explain_llm import PROMPT_VERSION, LLMExplainer, grounded
from app.messaging.llm import LLMError


def _quote(qty=7, min_qty=6) -> DecisionTrace:
    return DecisionTrace(kind=TraceKind.engine, action="assist_order", outcome={
        "action": "assist_order", "price": "3657.50", "skipped": [],
        "lines": [{"product_id": 1, "name": "Ketchup 800g", "requested": qty, "qty": qty,
                   "list_price": "550.00", "net_price": "522.50", "line_total": "3657.50",
                   "floor_clamped": True,
                   "offers": [{"offer_id": 3, "name": "Ketchup 5%", "discount_per_piece": "27.50",
                               "amount": "192.50", "min_qty": min_qty, "segment": None}],
                   "near_misses": []}]})


def _model(answer, calls=None):
    def complete_json(system, user, schema, name):
        if calls is not None:
            calls.append(user)
        if isinstance(answer, Exception):
            raise answer
        return {"text": answer}
    return complete_json


def test_rewords_a_quote_and_records_the_model():
    template = TemplateExplainer().explain(_quote(), Language.roman_ur).text
    assert "6" in template
    calls = []
    explainer = LLMExplainer(_model("Aap ne 6 se zyada Ketchup 800g liye, is liye discount mil gaya.", calls), "groq-x")
    result = explainer.explain(_quote(), Language.roman_ur)
    assert result.text.startswith("Aap ne 6 se zyada")
    assert (result.model, result.prompt_version) == ("groq-x", PROMPT_VERSION)
    assert "floor" not in calls[0]          # the floor never reaches the model


def test_a_new_number_falls_back_to_the_template():
    template = TemplateExplainer().explain(_quote(), Language.en)
    result = LLMExplainer(_model("You get 10% off Ketchup 800g."), "m").explain(_quote(), Language.en)
    assert result == template


def test_model_failure_falls_back_to_the_template():
    template = TemplateExplainer().explain(_quote(), Language.en)
    assert LLMExplainer(_model(LLMError("timeout")), "m").explain(_quote(), Language.en) == template
    assert LLMExplainer(_model(""), "m").explain(_quote(), Language.en) == template


class _Fixed:
    def __init__(self, text):
        self.text = text

    def explain(self, trace, language):
        return Explanation(text=self.text, model=None, prompt_version="t")


def test_reminders_suggestions_and_empty_quotes_cost_no_call():
    calls = []
    for outcome, text in (({"reminder": []}, "Assalam o Alaikum"), ({"prediction": {}}, "You usually order 7"),
                          ({"lines": []}, "")):
        trace = DecisionTrace(kind=TraceKind.engine, action="x", outcome=outcome)
        result = LLMExplainer(_model("x", calls), "m", fallback=_Fixed(text)).explain(trace, Language.en)
        assert result.text == text and result.model is None
    assert calls == []


def test_grounded():
    assert grounded("Rs 3,657.50 total, 7 pieces", "7 pieces, total Rs 3657.50")
    assert grounded("آپ نے ۷ لیے", "You took 7")
    assert not grounded("Rs 500 off", "Rs 50 off")
    assert not grounded("This is above our price floor", "This is a good price")
    assert not grounded("  ", "anything")
