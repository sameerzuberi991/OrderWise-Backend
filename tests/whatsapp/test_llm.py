"""app.whatsapp.llm with a stand-in Groq client: no network."""
from types import SimpleNamespace

import httpx
import pytest
from groq import APIConnectionError, APITimeoutError, RateLimitError

from app.config import Settings
from app.whatsapp import llm
from app.whatsapp.llm import get_client as real_get_client  # taken before conftest's no_groq replaces it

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
