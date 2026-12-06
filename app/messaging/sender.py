"""`send_message` is the one way the system sends a chat message to a retailer (the
agent's replies, Faizan's reminder job, offers). DATA ACCESS layer. What a person
types in the app (the shop, or the distributor stepping in) arrives through ingest.py.

It stores the message in the `messages` table and publishes it on Redis, so every
WebSocket open for that login, and for the distributor the chat is with, shows it at
once; a retailer who is not in the app sees it in the chat history next time. A
failed send never raises: the message has
already been handled (an order may be placed), so retrying the whole task would do
it twice. The failure is logged and returned.
"""
import logging
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, Optional

from sqlalchemy.orm import Session

from app.contracts import SendResult
from app.db import SessionLocal
from app.messaging import repository, session

log = logging.getLogger("orderwise.messaging")

# Set while capture() is active: messages go here and nowhere else.
_captured: ContextVar[Optional[list[dict]]] = ContextVar("messaging_captured", default=None)


@contextmanager
def capture() -> Iterator[list[dict]]:
    """While active, send_message keeps each message in the yielded list instead of
    storing and delivering it, so /dev/simulate can show the replies without
    writing them into the retailer's chat."""
    sent: list[dict] = []
    token = _captured.set(sent)
    try:
        yield sent
    finally:
        _captured.reset(token)


def send_message(user_id: int, text: str, db: Optional[Session] = None,
                 distributor_id: Optional[int] = None) -> SendResult:
    """Send `text` into this login's chat with `distributor_id`; without one, into the
    chat it used last (else the house distributor's). Pass `db` from inside a request
    or task that already has a session; without it, send_message opens its own."""
    if not text or not text.strip():
        raise ValueError("send_message needs text")

    captured = _captured.get()
    if captured is not None:
        message_id = f"captured-{uuid.uuid4()}"
        entry = {"id": message_id, "user_id": user_id, "text": text}
        if distributor_id is not None:   # the shared contract's shape stays as it was without one
            entry["distributor_id"] = distributor_id
        captured.append(entry)
        return SendResult(ok=True, provider="app", message_id=message_id)

    try:
        if db is not None:
            stored = _store(db, user_id, text, distributor_id)
        else:
            with SessionLocal() as own:
                stored = _store(own, user_id, text, distributor_id)
    except Exception as exc:   # the database is unreachable or refused the row
        log.exception("message to user %s not stored", user_id)
        return SendResult(ok=False, provider="app", error=f"{type(exc).__name__}: {exc}")

    try:
        session.publish_chat(user_id, stored)
    except Exception:   # stored, so the app shows it on its next load; only the live push failed
        log.warning("message %s to user %s stored but not pushed live", stored.id, user_id, exc_info=True)
    log.info("-> message %s to user %s", stored.id, user_id)
    return SendResult(ok=True, provider="app", message_id=str(stored.id))


def _store(db: Session, user_id: int, text: str, distributor_id: Optional[int]):
    retailer = repository.retailer_for_user(db, user_id)
    if distributor_id is None:
        distributor_id = repository.chat_partner(db, user_id)
    return repository.save_message(db, user_id, retailer.id if retailer else None, "out", text,
                                   distributor_id=distributor_id)
