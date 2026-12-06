"""Outside production, an unreachable REDIS_URL falls back to an in-memory Redis inside
the process, shared by the sync client (state) and the async one (the WebSocket)."""
import asyncio
from types import SimpleNamespace

import pytest

from app import redis_client

NOTHING_THERE = "redis://127.0.0.1:1/0"


@pytest.fixture
def use_settings(monkeypatch):
    def use(env: str, url: str = NOTHING_THERE) -> None:
        monkeypatch.setattr(redis_client, "get_settings", lambda: SimpleNamespace(env=env, redis_url=url))
        redis_client._memory_server.cache_clear()
        redis_client.get_redis.cache_clear()
    yield use
    redis_client._memory_server.cache_clear()
    redis_client.get_redis.cache_clear()


def test_without_redis_both_clients_share_one_in_memory_redis(use_settings):
    use_settings("development")
    redis_client.get_redis().set("conv:1", "state")

    async def read_and_hear():
        client = redis_client.new_async_redis()
        pubsub = client.pubsub()
        try:
            await pubsub.subscribe("chat:1")
            redis_client.get_redis().publish("chat:1", "hello")
            heard = None
            while heard is None:
                item = await pubsub.get_message(timeout=1)
                if item and item["type"] == "message":
                    heard = item["data"]
            return await client.get("conv:1"), heard
        finally:
            await pubsub.aclose()
            await client.aclose()

    assert asyncio.run(read_and_hear()) == ("state", "hello")


def test_production_never_falls_back(use_settings):
    use_settings("production")
    assert redis_client._memory_server() is None
