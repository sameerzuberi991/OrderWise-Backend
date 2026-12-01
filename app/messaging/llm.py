"""Model calls for the messaging agent (Unaiza). DATA ACCESS layer (external API).

The only file that talks to an LLM provider. It sends a prompt and a JSON
schema and returns the JSON the model wrote. The providers in LLM_PROVIDERS are
tried in order: "groq" today (decided 30 Nov 2026); "claude,groq" puts Claude
(structured output) in front with Groq as the retry. Anything that goes wrong
with every provider (no key, a timeout, an API error, unreadable JSON) becomes
LLMError, so the caller can fall back to the numbered menu. No business rules:
prompts live in prompts.py.
"""
import json
import logging
import time
from functools import lru_cache

import anthropic
from groq import Groq, GroqError

from app.config import get_settings

log = logging.getLogger("orderwise.messaging")


class LLMError(Exception):
    """The model gave no usable answer."""


@lru_cache
def get_client() -> Groq:
    settings = get_settings()
    if not settings.groq_api_key:
        raise LLMError("GROQ_API_KEY is not set")
    # No retries: one slow or failed call should reach the menu within the timeout.
    return Groq(api_key=settings.groq_api_key, timeout=settings.groq_timeout_seconds, max_retries=0)


@lru_cache
def get_claude_client() -> anthropic.Anthropic:
    settings = get_settings()
    if not settings.anthropic_api_key:
        raise LLMError("ANTHROPIC_API_KEY is not set")
    # No retries, for the same reason: the next provider (or the menu) takes over.
    return anthropic.Anthropic(api_key=settings.anthropic_api_key, timeout=settings.claude_timeout_seconds,
                               max_retries=0)


def complete_json(system: str, user: str, schema: dict, name: str) -> dict:
    """Ask each configured model in turn for one JSON object that matches `schema`
    (strict structured output). The first usable answer wins."""
    providers = get_settings().llm_provider_list
    failures = []
    for provider in providers:
        call = PROVIDERS.get(provider)
        if call is None:
            failures.append(f"{provider}: unknown provider")
            continue
        try:
            return call(system, user, schema, name)
        except LLMError as exc:
            failures.append(f"{provider}: {exc}")
            if len(providers) > 1:
                log.warning("%s gave no usable %s answer, trying the next model: %s", provider, name, exc)
    raise LLMError("; ".join(failures) or "LLM_PROVIDERS is empty")


def _groq_json(system: str, user: str, schema: dict, name: str) -> dict:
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


def _claude_json(system: str, user: str, schema: dict, name: str) -> dict:
    """Claude with structured output (output_config.format). Low effort and no
    sampling parameters: Claude Haiku 5.5 rejects temperature."""
    settings = get_settings()
    started = time.perf_counter()
    try:
        response = get_claude_client().messages.create(
            model=settings.claude_nlu_model,
            max_tokens=2048,  # room for adaptive thinking before the short JSON answer
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        )
    except anthropic.APIStatusError as exc:   # 4xx / 5xx, including 429
        raise LLMError(f"Claude {exc.status_code}: {exc.message}") from exc
    except anthropic.APIConnectionError as exc:   # includes APITimeoutError
        raise LLMError(f"Claude {type(exc).__name__}: {exc}") from exc
    if response.stop_reason in ("refusal", "max_tokens"):
        raise LLMError(f"Claude stopped: {response.stop_reason}")
    text = next((block.text for block in response.content if block.type == "text"), None)
    try:
        answer = json.loads(text) if text is not None else None
    except ValueError as exc:
        raise LLMError(f"ValueError: {exc}") from exc
    if not isinstance(answer, dict):
        raise LLMError("the model did not return a JSON object")
    log.info("%s answered %s in %d ms", settings.claude_nlu_model, name, (time.perf_counter() - started) * 1000)
    return answer


PROVIDERS = {"groq": _groq_json, "claude": _claude_json}
