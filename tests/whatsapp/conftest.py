"""Every WhatsApp test gets its own empty in-memory Redis, an empty outbox from the
stand-in sender, no Groq, and a stand-in embedding model: no server, network or download."""
import zlib
from types import SimpleNamespace

import fakeredis
import numpy as np
import pytest

from app.whatsapp import embeddings, llm, sender, service, session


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


@pytest.fixture(autouse=True)
def no_model_download(monkeypatch):
    monkeypatch.setattr(embeddings, "get_model", SpellingModel)


@pytest.fixture(autouse=True)
def no_groq(monkeypatch):
    """No test reaches Groq: understand() falls back to the rules unless a test
    stubs llm.complete_json itself."""
    def refuse():
        raise llm.LLMError("Groq is not called from tests")

    def refuse_claude():
        raise llm.LLMError("Claude is not called from tests")
    monkeypatch.setattr(llm, "get_client", refuse)
    monkeypatch.setattr(llm, "get_claude_client", refuse_claude)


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
