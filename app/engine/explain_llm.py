"""The LLM explainer: rewords the template's explanation, from the decision trace only.

The engine decides; this only phrases the decision for the retailer, in their
own language (English, Roman Urdu, or Urdu script). It calls the messaging
agent's model chain (`app.messaging.llm`, Groq today, decided 4 Dec 2026), so
this package never imports a model provider itself.

Grounding, so the wording can never say something the decision did not:
- The model sees the template's explanation and a slim copy of the trace outcome,
  with the price floor removed (the floor is the distributor's private limit).
- Every number in the model's answer must already be in the template text.
  A new number, an empty answer, a mention of the floor or any model error
  means the template's wording is used instead (graceful degradation).
- Only chat quotes are reworded. Reminders keep their fixed message (one agreed
  format), dashboard "Why?" texts keep the template (no model call per card on
  page load), and a quote with nothing to explain stays empty.

Each trace records which model wrote its explanation and the prompt version,
so the FYP-II faithfulness evaluation can tell LLM wording from template wording.
"""
import json
import logging
import re
from collections.abc import Callable

from app.contracts import DecisionTrace, Language
from app.engine.explain import TemplateExplainer
from app.engine.ports import Explanation

log = logging.getLogger("orderwise.engine")

PROMPT_VERSION = "explain-llm-v1"

CompleteJson = Callable[[str, str, dict, str], dict]

_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
    "additionalProperties": False,
}

_LANGUAGE = {
    Language.en: "simple, friendly English",
    Language.roman_ur: ("casual Roman Urdu (Urdu in Latin letters) with everyday English words like discount, "
                        "order, stock, per piece and total, the way a distributor's salesman texts"),
    Language.mixed: ("casual Roman Urdu (Urdu in Latin letters) with everyday English words like discount, "
                     "order, stock, per piece and total, the way a distributor's salesman texts"),
    Language.ur: "Urdu in Urdu script, keeping product names, numbers and 'Rs' exactly as written",
}

SYSTEM = """You write one short chat message for a shop owner in Pakistan who orders stock from a distributor.
You are given EXPLANATION, the correct facts about a decision the pricing engine already made, and
DECISION, the same decision as data. Rewrite EXPLANATION so it reads naturally in the language asked for.

Rules:
- Say only what EXPLANATION says. Add no reason, offer, promise, price or date of your own.
- Copy every number, amount and product name exactly. Do not round or convert them.
- Never mention a minimum price, price floor, cost or margin.
- At most three sentences. No greeting, no sign-off, no emojis, no markdown.
Answer as JSON: {"text": "..."}"""

_FLOOR_WORDS = re.compile(r"\bfloor\b|\bminimum price\b|\bmargin\b", re.IGNORECASE)
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set[str]:
    """'Rs 1,250.50 and 12 pcs' -> {'1250.50', '12'}. Urdu-script digits count too."""
    text = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    return {n.replace(",", "") for n in _NUMBER.findall(text)}


def _slim(outcome: dict) -> dict:
    """The outcome without anything that reveals the price floor."""
    slim = {k: v for k, v in outcome.items() if k not in ("lines",)}
    if "lines" in outcome:
        slim["lines"] = [{k: v for k, v in line.items() if k != "floor_clamped"} for line in outcome["lines"]]
    return slim


def grounded(answer: str, template: str) -> bool:
    """True when the answer states no number the template does not, and never names the floor."""
    return bool(answer.strip()) and not _FLOOR_WORDS.search(answer) and _numbers(answer) <= _numbers(template)


class LLMExplainer:
    """Rewords the template's explanation with the model chain; the template whenever that fails."""

    def __init__(self, complete_json: CompleteJson | None = None, model_name: str | None = None,
                 fallback: TemplateExplainer | None = None):
        self._complete_json = complete_json
        self._model_name = model_name
        self._fallback = fallback or TemplateExplainer()

    def explain(self, trace: DecisionTrace, language: Language) -> Explanation:
        template = self._fallback.explain(trace, language)
        if not template.text or "reminder" in trace.outcome or "prediction" in trace.outcome:
            return template
        complete_json, model_name = self._chain()
        user = json.dumps({"language": _LANGUAGE.get(language, _LANGUAGE[Language.roman_ur]),
                           "EXPLANATION": template.text, "DECISION": _slim(trace.outcome)}, ensure_ascii=False)
        try:
            answer = complete_json(SYSTEM, user, _SCHEMA, "explanation").get("text", "")
        except Exception as exc:  # LLMError, or anything unexpected: never break a decision over wording
            log.warning("explanation model failed, using the template: %s", exc)
            return template
        answer = " ".join(str(answer).split())
        if not grounded(answer, template.text):
            log.warning("explanation model added facts or named the floor, using the template: %r", answer)
            return template
        return Explanation(text=answer, model=model_name, prompt_version=PROMPT_VERSION)

    def _chain(self) -> tuple[CompleteJson, str]:
        if self._complete_json is not None:
            return self._complete_json, self._model_name or "llm"
        from app.config import get_settings
        from app.messaging.llm import complete_json
        settings = get_settings()
        names = {"groq": settings.groq_model, "claude": settings.claude_nlu_model}
        model = "+".join(names.get(p, p) for p in settings.llm_provider_list)
        return complete_json, self._model_name or model
