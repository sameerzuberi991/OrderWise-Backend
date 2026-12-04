"""Shared Redis connection (conversation sessions, short-lived state)."""
from functools import lru_cache

import redis

from app.config import get_settings


@lru_cache
def get_redis() -> "redis.Redis":
    return redis.Redis.from_url(get_settings().redis_url, decode_responses=True)


def new_async_redis() -> "redis.asyncio.Redis":
    """A fresh asyncio client, for one WebSocket's subscription (its own connection,
    closed when the socket closes)."""
    import redis.asyncio
    return redis.asyncio.Redis.from_url(get_settings().redis_url, decode_responses=True)
