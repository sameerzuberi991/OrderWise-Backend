"""Conversation state in Redis (Unaiza). DATA ACCESS layer.

Keys: wa:conv:{phone} (ConversationState, 24 h), wa:seen:{wamid} (dedupe, 48 h)
and wa:placed:{trace_id} (a confirmed quote, 24 h).
Reads and writes only: no business rules, no Postgres, no FastAPI.
"""
import logging

from pydantic import ValidationError

from app.redis_client import get_redis
from app.whatsapp.types import ConversationState

log = logging.getLogger("orderwise.whatsapp")

CONV_TTL = 24 * 60 * 60   # seconds; every save starts the 24 hours again
SEEN_TTL = 48 * 60 * 60   # long enough to outlast Meta's retries of one delivery


def conv_key(phone: str) -> str:
    return f"wa:conv:{phone}"


def seen_key(wamid: str) -> str:
    return f"wa:seen:{wamid}"


def load_session(phone: str) -> ConversationState:
    """The conversation so far, or a fresh one when none is stored or the stored
    one no longer fits ConversationState (its fields changed since it was saved)."""
    raw = get_redis().get(conv_key(phone))
    if raw is None:
        return ConversationState()
    try:
        return ConversationState.model_validate_json(raw)
    except ValidationError:
        log.warning("dropped an unreadable session for %s", phone)
        return ConversationState()


def save_session(phone: str, state: ConversationState) -> None:
    get_redis().set(conv_key(phone), state.model_dump_json(), ex=CONV_TTL)


def mark_seen(wamid: str) -> bool:
    """True the first time a message id arrives, False for a repeat. A single
    SET NX EX (SETNX and its expiry in one step), so two deliveries of the same
    message arriving together cannot both get True."""
    return bool(get_redis().set(seen_key(wamid), "1", nx=True, ex=SEEN_TTL))


def claim_decision(trace_id: str) -> bool:
    """True only for the first caller per quote, so two "haan" messages handled at the
    same time place one order. One SET NX EX, like mark_seen."""
    return bool(get_redis().set(placed_key(trace_id), "1", nx=True, ex=CONV_TTL))


def release_decision(trace_id: str) -> None:
    """Undo claim_decision after placing the order failed."""
    get_redis().delete(placed_key(trace_id))


def placed_key(trace_id: str) -> str:
    return f"wa:placed:{trace_id}"


def forget_seen(wamid: str) -> None:
    """Undo mark_seen, so Meta's next delivery of this message counts as new."""
    get_redis().delete(seen_key(wamid))
