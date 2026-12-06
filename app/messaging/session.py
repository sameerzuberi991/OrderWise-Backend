"""Conversation state and live delivery in Redis (Unaiza). DATA ACCESS layer.

Keys: conv:{user_id} (ConversationState, 24 h; conv:{user_id}:{distributor_id} for a
chat with any distributor but the house one), seen:{message_id} (dedupe, 48 h)
and placed:{trace_id} (a confirmed quote, 24 h). Channel chat:{user_id} carries
each new chat message to the WebSockets open for that login, whichever process
(API or Celery worker) wrote it: a shop's chat goes to the shop and to the
distributor it is with; a chat between distributors to both of them.
Reads and writes only: no business rules, no Postgres, no FastAPI.
"""
import json
import logging
from collections.abc import AsyncIterator, Callable
from typing import Optional

from pydantic import ValidationError

from app.messaging.types import AssistantMessage, ChatMessage, ConversationState, PeerMessage
from app.redis_client import get_redis, new_async_redis

log = logging.getLogger("orderwise.messaging")

CONV_TTL = 24 * 60 * 60   # seconds; every save starts the 24 hours again
SEEN_TTL = 48 * 60 * 60   # long enough to outlast the app's retries of one send


def conv_key(user_id: int, scope: Optional[int] = None) -> str:
    """`scope` is the distributor the chat is with: each chat has its own conversation.
    None (the house distributor) keeps the key chats had before there were several."""
    return f"conv:{user_id}" if scope is None else f"conv:{user_id}:{scope}"


def seen_key(message_id: str) -> str:
    """message_id is "{user_id}:{the app's id}", so two logins can never collide."""
    return f"seen:{message_id}"


def placed_key(trace_id: str) -> str:
    return f"placed:{trace_id}"


def chat_channel(user_id: int) -> str:
    return f"chat:{user_id}"


def load_session(user_id: int, scope: Optional[int] = None) -> ConversationState:
    """The conversation so far, or a fresh one when none is stored or the stored
    one no longer fits ConversationState (its fields changed since it was saved)."""
    raw = get_redis().get(conv_key(user_id, scope))
    if raw is None:
        return ConversationState()
    try:
        return ConversationState.model_validate_json(raw)
    except ValidationError:
        log.warning("dropped an unreadable session for user %s", user_id)
        return ConversationState()


def save_session(user_id: int, state: ConversationState, scope: Optional[int] = None) -> None:
    get_redis().set(conv_key(user_id, scope), state.model_dump_json(), ex=CONV_TTL)


def mark_seen(message_id: str) -> bool:
    """True the first time a message id arrives, False for a repeat. A single
    SET NX EX (SETNX and its expiry in one step), so two sends of the same
    message arriving together cannot both get True."""
    return bool(get_redis().set(seen_key(message_id), "1", nx=True, ex=SEEN_TTL))


def forget_seen(message_id: str) -> None:
    """Undo mark_seen, so the app's next retry of this message counts as new."""
    get_redis().delete(seen_key(message_id))


def claim_decision(trace_id: str) -> bool:
    """True only for the first caller per quote, so two "haan" messages handled at the
    same time place one order. One SET NX EX, like mark_seen."""
    return bool(get_redis().set(placed_key(trace_id), "1", nx=True, ex=CONV_TTL))


def release_decision(trace_id: str) -> None:
    """Undo claim_decision after placing the order failed."""
    get_redis().delete(placed_key(trace_id))


def publish(user_id: int, event: dict) -> None:
    """Hand an event to every WebSocket open for this login. Nobody listening is fine:
    the message is already stored, and the app loads it next time it opens."""
    get_redis().publish(chat_channel(user_id), json.dumps(event, default=str))


def publish_chat(user_id: int, message: ChatMessage) -> None:
    """A stored message in a shop's chat, live on both sides: the shop's login
    (`user_id`) and the distributor the chat is with."""
    event = {"type": "message", "message": message.model_dump(mode="json")}
    publish(user_id, event)
    if message.distributor_id is not None and message.distributor_id != user_id:
        publish(message.distributor_id, event)


def publish_peer(message: PeerMessage) -> None:
    """A stored message between two distributors, live for both of them."""
    event = {"type": "direct", "message": message.model_dump(mode="json")}
    for user_id in {message.sender_id, message.recipient_id}:
        publish(user_id, event)


def publish_assistant(user_id: int, message: AssistantMessage) -> None:
    """A stored message in the login's own assistant chat (to their other tabs too)."""
    publish(user_id, {"type": "assistant", "message": message.model_dump(mode="json")})


def publish_read(reader_id: int, sender_id: int, up_to: int) -> None:
    """Tell `sender_id` that `reader_id` has read their messages up to `up_to`."""
    publish(sender_id, {"type": "read", "by": reader_id, "up_to": up_to})


async def events(user_id: int, on_subscribed: Optional[Callable[[], None]] = None) -> AsyncIterator[dict]:
    """Every event published for this login from now on, until the caller stops.
    `on_subscribed` is called once the subscription is live."""
    client = new_async_redis()
    pubsub = client.pubsub()
    await pubsub.subscribe(chat_channel(user_id))
    if on_subscribed is not None:
        on_subscribed()
    try:
        async for item in pubsub.listen():
            if item.get("type") == "message":
                yield json.loads(item["data"])
    finally:
        await pubsub.unsubscribe(chat_channel(user_id))
        await pubsub.aclose()
        await client.aclose()
