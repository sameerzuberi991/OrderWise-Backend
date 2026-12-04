"""app.messaging.llm with stand-in Groq and Claude clients: no network."""
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from groq import APIConnectionError, APITimeoutError, RateLimitError

from app.config import Settings
from app.messaging import llm
from app.messaging.llm import get_claude_client as real_get_claude_client  # taken before conftest stands in
from app.messaging.llm import get_client as real_get_client  # taken before conftest's no_groq replaces it

SCHEMA = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
REQUEST = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")


class FakeCompletions:
    def __init__(self, result):
        self.result, self.calls = result, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.result, Exception):
            raise self.result
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.result))])


@pytest.fixture()
def groq_answers(monkeypatch):
    """Make the stand-in client answer `result`: JSON text, or an exception to raise."""
    def answer(result, **settings):
        fake = FakeCompletions(result)
        monkeypatch.setattr(llm, "get_client", lambda: SimpleNamespace(chat=SimpleNamespace(completions=fake)))
        monkeypatch.setattr(llm, "get_settings", lambda: Settings(_env_file=None, groq_api_key="test-key", **settings))
        return fake
    return answer


def test_the_models_json_comes_back_as_a_dict(groq_answers):
    fake = groq_answers('{"type": "greeting"}')
    assert llm.complete_json("system text", "user text", SCHEMA, "intent") == {"type": "greeting"}
    [call] = fake.calls
    assert call["model"] == "openai/gpt-oss-20b"
    assert (call["temperature"], call["reasoning_effort"]) == (0, "low")
    assert call["messages"] == [{"role": "system", "content": "system text"}, {"role": "user", "content": "user text"}]
    assert call["response_format"] == {"type": "json_schema",
                                       "json_schema": {"name": "intent", "strict": True, "schema": SCHEMA}}


def test_reasoning_effort_is_left_out_when_blank(groq_answers):
    fake = groq_answers("{}", groq_reasoning_effort="")
    llm.complete_json("s", "u", SCHEMA, "intent")
    assert "reasoning_effort" not in fake.calls[0]


@pytest.mark.parametrize("result", [
    APITimeoutError(request=REQUEST),
    APIConnectionError(request=REQUEST),
    RateLimitError("rate limited", response=httpx.Response(429, request=REQUEST), body=None),
    "not json",
    "[1, 2]",
    None,
], ids=["timeout", "connection", "rate-limit", "not-json", "not-an-object", "empty"])
def test_anything_unusable_becomes_llm_error(groq_answers, result):
    groq_answers(result)
    with pytest.raises(llm.LLMError):
        llm.complete_json("s", "u", SCHEMA, "intent")


def test_without_a_key_there_is_no_client(monkeypatch):
    monkeypatch.setattr(llm, "get_settings", lambda: Settings(_env_file=None, groq_api_key=""))
    real_get_client.cache_clear()
    with pytest.raises(llm.LLMError):
        real_get_client()


def test_the_client_never_retries_and_uses_the_timeout(monkeypatch):
    made = []
    monkeypatch.setattr(llm, "Groq", lambda **kwargs: made.append(kwargs) or "client")
    monkeypatch.setattr(llm, "get_settings",
                        lambda: Settings(_env_file=None, groq_api_key="test-key", groq_timeout_seconds=5))
    real_get_client.cache_clear()
    try:
        assert real_get_client() == "client"
    finally:
        real_get_client.cache_clear()
    assert made == [{"api_key": "test-key", "timeout": 5.0, "max_retries": 0}]


# ---------------------------------------------------------------- Claude in front of Groq (LLM_PROVIDERS)
class FakeMessages:
    def __init__(self, result):
        self.result, self.calls = result, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self.result, Exception):
            raise self.result
        if isinstance(self.result, SimpleNamespace):
            return self.result
        return SimpleNamespace(stop_reason="end_turn", content=[
            SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=self.result)])


@pytest.fixture()
def both_answer(monkeypatch):
    """Claude and Groq both stood in for; LLM_PROVIDERS=claude,groq."""
    def answer(claude_result, groq_result='{"from": "groq"}', **settings):
        claude, groq = FakeMessages(claude_result), FakeCompletions(groq_result)
        monkeypatch.setattr(llm, "get_claude_client", lambda: SimpleNamespace(messages=claude))
        monkeypatch.setattr(llm, "get_client", lambda: SimpleNamespace(chat=SimpleNamespace(completions=groq)))
        monkeypatch.setattr(llm, "get_settings", lambda: Settings(
            _env_file=None, groq_api_key="g", anthropic_api_key="a", llm_providers="claude,groq", **settings))
        return claude, groq
    return answer


def test_claude_answers_first_with_structured_output_and_groq_is_not_asked(both_answer):
    claude, groq = both_answer('{"type": "greeting"}')
    assert llm.complete_json("system text", "user text", SCHEMA, "intent") == {"type": "greeting"}
    [call] = claude.calls
    assert call["model"] == "claude-haiku-5-5"
    assert call["system"] == "system text"
    assert call["messages"] == [{"role": "user", "content": "user text"}]
    assert call["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}}
    assert "temperature" not in call   # Claude Haiku 5.5 rejects sampling parameters
    assert groq.calls == []


CLAUDE_REQUEST = httpx.Request("POST", "https://api.anthropic.com/v1/messages")


@pytest.mark.parametrize("result", [
    anthropic.APITimeoutError(request=CLAUDE_REQUEST),
    anthropic.APIConnectionError(request=CLAUDE_REQUEST),
    anthropic.RateLimitError("rate limited", response=httpx.Response(429, request=CLAUDE_REQUEST), body=None),
    anthropic.InternalServerError("overloaded", response=httpx.Response(529, request=CLAUDE_REQUEST), body=None),
    SimpleNamespace(stop_reason="refusal", content=[]),
    SimpleNamespace(stop_reason="max_tokens", content=[SimpleNamespace(type="thinking", thinking="")]),
    "not json",
    "[1, 2]",
], ids=["timeout", "connection", "rate-limit", "overloaded", "refusal", "max-tokens", "not-json", "not-an-object"])
def test_when_claude_gives_nothing_usable_groq_answers(both_answer, result):
    claude, groq = both_answer(result)
    assert llm.complete_json("s", "u", SCHEMA, "intent") == {"from": "groq"}
    assert len(claude.calls) == 1 and len(groq.calls) == 1


def test_when_every_model_fails_the_error_names_each(both_answer):
    both_answer("not json", groq_result="also not json")
    with pytest.raises(llm.LLMError, match="claude: .*; groq: "):
        llm.complete_json("s", "u", SCHEMA, "intent")


def test_an_unknown_provider_is_skipped_not_fatal(groq_answers):
    groq_answers('{"ok": 1}', llm_providers="gemini,groq")
    assert llm.complete_json("s", "u", SCHEMA, "intent") == {"ok": 1}


def test_the_claude_client_never_retries_and_uses_its_timeout(monkeypatch):
    made = []
    monkeypatch.setattr(llm.anthropic, "Anthropic", lambda **kwargs: made.append(kwargs) or "client")
    monkeypatch.setattr(llm, "get_settings", lambda: Settings(_env_file=None, anthropic_api_key="a",
                                                              claude_timeout_seconds=4))
    real_get_claude_client.cache_clear()
    try:
        assert real_get_claude_client() == "client"
    finally:
        real_get_claude_client.cache_clear()
    assert made == [{"api_key": "a", "timeout": 4.0, "max_retries": 0}]
