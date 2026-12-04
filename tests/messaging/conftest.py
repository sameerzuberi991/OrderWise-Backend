"""Every messaging test gets its own empty in-memory Redis (one server behind both the
sync and the asyncio client, so a publish reaches a WebSocket's subscription), no
Groq or Claude, and a stand-in embedding model: no server, network or download.

Sends are captured by default: `sender.outbox` lists what send_message was asked to
send. A test that needs messages really stored and pushed asks for `real_send`."""
import zlib
from types import SimpleNamespace

import fakeredis
import numpy as np
import pytest

from app.messaging import embeddings, ingest, llm, sender, service, session


class SpellingModel:
    """Stands in for the sentence-transformers model: texts that share letter
    triples get similar vectors. Deterministic, and nothing to download."""
    def encode(self, texts, normalize_embeddings=False):
        vectors = np.zeros((len(texts), embeddings.DIMENSION))
        for row, text in enumerate(texts):
            padded = f"  {text} "
            for i in range(len(padded) - 2):
                vectors[row, zlib.crc32(padded[i:i + 3].encode()) % embeddings.DIMENSION] += 1
        if normalize_embeddings:
            vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        return vectors


# SpellingModel scores sit on their own scale (the shared "query: " prefix lifts them
# all): words we don't sell score about 0.59-0.72 against the catalogue, partial
# names like "masala" about 0.80.
SPELLING_NOT_STOCKED_BELOW = 0.75


@pytest.fixture(autouse=True)
def no_model_download(monkeypatch):
    monkeypatch.setattr(embeddings, "get_model", SpellingModel)
    monkeypatch.setattr(service, "NOT_STOCKED_BELOW", SPELLING_NOT_STOCKED_BELOW)


@pytest.fixture(autouse=True)
def no_llm(monkeypatch):
    """No test reaches Groq or Claude: understand() falls back to the rules unless a
    test stubs llm.complete_json itself."""
    def refuse():
        raise llm.LLMError("Groq is not called from tests")

    def refuse_claude():
        raise llm.LLMError("Claude is not called from tests")
    monkeypatch.setattr(llm, "get_client", refuse)
    monkeypatch.setattr(llm, "get_claude_client", refuse_claude)


@pytest.fixture(autouse=True)
def fake_redis(monkeypatch):
    server = fakeredis.FakeServer()
    fake = fakeredis.FakeRedis(server=server, decode_responses=True)
    monkeypatch.setattr(session, "get_redis", lambda: fake)
    monkeypatch.setattr(session, "new_async_redis",
                        lambda: fakeredis.FakeAsyncRedis(server=server, decode_responses=True))
    return fake


@pytest.fixture(autouse=True)
def outbox(request, monkeypatch):
    """What send_message was asked to send, in order: {"id", "user_id", "text"}."""
    if "real_send" in request.fixturenames:
        yield None
        return
    with sender.capture() as sent:
        monkeypatch.setattr(sender, "outbox", sent, raising=False)
        yield sent


@pytest.fixture()
def real_send():
    """Messages are stored in the messages table and published, as in production."""


@pytest.fixture()
def queued(monkeypatch):
    """Stands in for the process_inbound task: records what accept_message queues
    instead of running it, for tests that stop at the hand-off."""
    payloads: list[dict] = []
    monkeypatch.setattr(ingest, "process_inbound", SimpleNamespace(delay=payloads.append))
    return payloads
