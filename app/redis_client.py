"""Shared Redis connection (conversation sessions, short-lived state).

Outside production, when nothing answers at REDIS_URL, the app uses an in-memory
Redis inside this process instead (fakeredis), so chat works on a laptop with no Redis
installed. That data is lost when the server restarts (including a --reload) and is
not shared with any other process, such as a Celery worker or a second API worker.
"""
import logging
import re
from functools import lru_cache
from typing import Any, Optional

import redis

from app.config import get_settings

log = logging.getLogger("orderwise.redis")


@lru_cache
def _memory_server() -> Optional[Any]:
    """The in-memory stand-in this process uses, or None when it uses REDIS_URL.
    Decided once per process, on first use."""
    settings = get_settings()
    if settings.env == "production":
        return None
    try:
        redis.Redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=1).ping()
        return None
    except redis.RedisError:
        pass
    shown = re.sub(r"//[^@/]*@", "//***@", settings.redis_url)   # keep a password out of the log
    try:
        import fakeredis
    except ImportError:
        log.warning("Redis at %s is not reachable, and fakeredis is not installed to stand in for it", shown)
        return None
    log.warning("Redis at %s is not reachable: using an in-memory Redis inside this process. "
                "Chat state is lost when the server restarts.", shown)
    return fakeredis.FakeServer()


@lru_cache
def get_redis() -> "redis.Redis":
    server = _memory_server()
    if server is not None:
        import fakeredis
        return fakeredis.FakeRedis(server=server, decode_responses=True)
    return redis.Redis.from_url(get_settings().redis_url, decode_responses=True)


def new_async_redis() -> "redis.asyncio.Redis":
    """A fresh asyncio client, for one WebSocket's subscription (its own connection,
    closed when the socket closes)."""
    server = _memory_server()
    if server is not None:
        import fakeredis
        return fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
    import redis.asyncio
    return redis.asyncio.Redis.from_url(get_settings().redis_url, decode_responses=True)
