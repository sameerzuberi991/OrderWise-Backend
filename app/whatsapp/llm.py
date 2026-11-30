"""Groq chat completions (Unaiza). DATA ACCESS layer (external API).

The only file that talks to an LLM provider. It sends a prompt and a JSON
schema and returns the JSON the model wrote. Anything that goes wrong (no key,
a timeout, an API error, unreadable JSON) becomes LLMError, so the caller can
fall back to the numbered menu. No business rules: prompts live in prompts.py.
"""
import json
import logging
import time
from functools import lru_cache

from groq import Groq, GroqError

from app.config import get_settings

log = logging.getLogger("orderwise.whatsapp")


class LLMError(Exception):
    """The model gave no usable answer."""


@lru_cache
def get_client() -> Groq:
    settings = get_settings()
    if not settings.groq_api_key:
        raise LLMError("GROQ_API_KEY is not set")
    # No retries: one slow or failed call should reach the menu within the timeout.
    return Groq(api_key=settings.groq_api_key, timeout=settings.groq_timeout_seconds, max_retries=0)


def complete_json(system: str, user: str, schema: dict, name: str) -> dict:
    """Ask the model for one JSON object that matches `schema` (strict structured output)."""
    settings = get_settings()
    extra = {"reasoning_effort": settings.groq_reasoning_effort} if settings.groq_reasoning_effort else {}
    started = time.perf_counter()
    try:
        response = get_client().chat.completions.create(
            model=settings.groq_model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={"type": "json_schema",
                             "json_schema": {"name": name, "strict": True, "schema": schema}},
            temperature=0,
            **extra,
        )
        answer = json.loads(response.choices[0].message.content)
    except (GroqError, ValueError, TypeError, IndexError, AttributeError) as exc:
        raise LLMError(f"{type(exc).__name__}: {exc}") from exc
    if not isinstance(answer, dict):
        raise LLMError("the model did not return a JSON object")
    log.info("%s answered %s in %d ms", settings.groq_model, name, (time.perf_counter() - started) * 1000)
    return answer
