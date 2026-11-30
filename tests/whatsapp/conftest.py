"""Every WhatsApp test gets its own empty in-memory Redis, so none needs a Redis
server, and an empty outbox from the stand-in sender."""
from types import SimpleNamespace

import fakeredis
import pytest

from app.whatsapp import llm, sender, service, session


@pytest.fixture(autouse=True)
def no_groq(monkeypatch):
    """No test reaches Groq: understand() falls back to the rules unless a test
    stubs llm.complete_json itself."""
    def refuse():
        raise llm.LLMError("Groq is not called from tests")
    monkeypatch.setattr(llm, "get_client", refuse)


@pytest.fixture(autouse=True)
def fake_redis(monkeypatch):
    fake = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(session, "get_redis", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def empty_outbox():
    sender.outbox.clear()
    yield
    sender.outbox.clear()


@pytest.fixture()
def queued(monkeypatch):
    """Stands in for the process_inbound task: records what accept_webhook queues
    instead of running it, for tests that stop at the hand-off."""
    payloads: list[dict] = []
    monkeypatch.setattr(service, "process_inbound", SimpleNamespace(delay=payloads.append))
    return payloads
