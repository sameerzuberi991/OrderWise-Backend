"""Receiving a message from the app's chat (Unaiza). SERVICE layer, runs in the request.

Called by POST /messages and the chat WebSocket once the router has checked the
login. It checks the message, drops a repeat of one already received (the app
retries a send it isn't sure arrived), stores it, shows it on the retailer's other
open tabs, and queues the work for the worker, so the request returns at once.
No FastAPI, no SQL and no Redis calls here.
"""
import logging
import re
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.messaging import repository, session
from app.messaging.types import ChatMessage, InboundMessage
from app.tasks.messaging_tasks import process_inbound

log = logging.getLogger("orderwise.messaging")

MAX_TEXT = 1000   # characters; a chat message, not a document
_CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")   # e.g. crypto.randomUUID()


class BadMessage(ValueError):
    """The app sent something that isn't a chat message we can take."""


def parse_inbound(payload: dict, user_id: int) -> InboundMessage:
    """The app's {id, text} as an InboundMessage, or BadMessage saying what is wrong."""
    if not isinstance(payload, dict):
        raise BadMessage("a message is a JSON object with id and text")
    client_id = str(payload.get("id") or "").strip()
    text = str(payload.get("text") or "").strip()
    if not _CLIENT_ID.fullmatch(client_id):
        raise BadMessage("id must be 8-64 letters, digits, - or _ (a UUID works)")
    if not text:
        raise BadMessage("the message is empty")
    if len(text) > MAX_TEXT:
        raise BadMessage(f"the message is longer than {MAX_TEXT} characters")
    return InboundMessage(message_id=client_id, user_id=user_id, text=text, ts=datetime.now(timezone.utc))


def accept_message(db: Session, user_id: int, payload: dict) -> ChatMessage:
    """Take one message from a logged-in retailer. Returns it as stored; a repeat of
    a message already received comes back as that message and is not queued again."""
    msg = parse_inbound(payload, user_id)
    first_time = session.mark_seen(f"{user_id}:{msg.message_id}")
    retailer = repository.retailer_for_user(db, user_id)
    stored = repository.save_message(db, user_id, retailer.id if retailer else None, "in", msg.text,
                                     client_id=msg.message_id)
    if not first_time:
        log.info("skipped %s from user %s: already received", msg.message_id, user_id)
        return stored
    session.publish(user_id, {"type": "message", "message": stored.model_dump(mode="json")})
    try:
        process_inbound.delay(msg.model_dump(mode="json"))
    except Exception:
        session.forget_seen(f"{user_id}:{msg.message_id}")   # so the app's retry is processed
        raise
    return stored
