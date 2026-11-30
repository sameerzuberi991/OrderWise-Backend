"""Every WhatsApp test gets its own empty in-memory Redis, so none needs a Redis server."""
import fakeredis
import pytest

from app.whatsapp import session


@pytest.fixture(autouse=True)
def fake_redis(monkeypatch):
    fake = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(session, "get_redis", lambda: fake)
    return fake
