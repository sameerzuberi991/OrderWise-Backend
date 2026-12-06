"""Receiving a message from the app's chat (Unaiza). SERVICE layer, runs in the request.

Called by the chat routes and the WebSocket once the router has checked the login.
A shop's message: it checks the message, drops a repeat of one already received (the
app retries a send it isn't sure arrived), stores it, shows it live on both sides of
the chat, and queues the agent's work for the worker, so the request returns at once.
A distributor's message (into a shop's chat, or to another distributor) is checked,
stored and shown live; no agent works on it. A note in the login's own assistant
chat is stored, shown live and queued for the assistant. Forwarding sends a copy of
a message from one of the login's chats into others, marked as forwarded.
No FastAPI, no SQL and no Redis calls here.
"""
import logging
import re
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.messaging import repository, session
from app.messaging.types import AssistantMessage, ChatMessage, ChatRef, InboundMessage, PeerMessage
from app.tasks.messaging_tasks import process_inbound, process_note

log = logging.getLogger("orderwise.messaging")

MAX_TEXT = 1000            # characters; a chat message, not a document
MAX_FORWARDED_TEXT = 4000  # a forwarded quote from the assistant can be longer than anyone types
MAX_FORWARD_TO = 5         # chats one message is forwarded to at once, as on WhatsApp
_CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")   # e.g. crypto.randomUUID()


class BadMessage(ValueError):
    """The app sent something that isn't a chat message we can take."""


class NoSuchChat(BadMessage):
    """The shop or distributor named is not on OrderWise (or can't chat)."""


def _id_and_text(payload: dict, longest: int = MAX_TEXT) -> tuple[str, str]:
    """The app's {id, text}, checked, or BadMessage saying what is wrong."""
    if not isinstance(payload, dict):
        raise BadMessage("a message is a JSON object with id and text")
    client_id = str(payload.get("id") or "").strip()
    text = str(payload.get("text") or "").strip()
    if not _CLIENT_ID.fullmatch(client_id):
        raise BadMessage("id must be 8-64 letters, digits, - or _ (a UUID works)")
    if not text:
        raise BadMessage("the message is empty")
    if len(text) > longest:
        raise BadMessage(f"the message is longer than {longest} characters")
    return client_id, text


def _longest(forwarded: bool) -> int:
    return MAX_FORWARDED_TEXT if forwarded else MAX_TEXT


def parse_inbound(payload: dict, user_id: int, forwarded: bool = False) -> InboundMessage:
    """The app's {id, text, distributor_id?} as an InboundMessage, or BadMessage saying what is wrong."""
    client_id, text = _id_and_text(payload, _longest(forwarded))
    distributor_id = payload.get("distributor_id")
    if distributor_id is not None and (isinstance(distributor_id, bool) or not isinstance(distributor_id, int)):
        raise BadMessage("distributor_id must be a number")
    return InboundMessage(message_id=client_id, user_id=user_id, text=text, ts=datetime.now(timezone.utc),
                          distributor_id=distributor_id)


def accept_message(db: Session, user_id: int, payload: dict, forwarded: bool = False) -> ChatMessage:
    """Take one message from a logged-in retailer, for the distributor it names (the
    house distributor when it names none). Returns it as stored; a repeat of a message
    already received comes back as that message and is not queued again. A forwarded
    message is answered like any other: the shop sent it into this chat."""
    msg = parse_inbound(payload, user_id, forwarded)
    if msg.distributor_id is None:
        msg = msg.model_copy(update={"distributor_id": repository.house_distributor_id(db)})
    elif repository.distributor_contact(db, msg.distributor_id) is None:
        raise NoSuchChat("that distributor is not on OrderWise")
    first_time = session.mark_seen(f"{user_id}:{msg.message_id}")
    retailer = repository.retailer_for_user(db, user_id)
    stored = repository.save_message(db, user_id, retailer.id if retailer else None, "in", msg.text,
                                     client_id=msg.message_id, distributor_id=msg.distributor_id,
                                     forwarded=forwarded)
    if not first_time:
        log.info("skipped %s from user %s: already received", msg.message_id, user_id)
        return stored
    session.publish_chat(user_id, stored)
    try:
        process_inbound.delay(msg.model_dump(mode="json"))
    except Exception:
        session.forget_seen(f"{user_id}:{msg.message_id}")   # so the app's retry is processed
        raise
    return stored


def accept_from_distributor(db: Session, distributor_id: int, retailer_id: int, payload: dict,
                            forwarded: bool = False) -> ChatMessage:
    """A message the distributor typed into a shop's chat, as from their side of it
    (author_id = them, so the app can tell it from the assistant's). The assistant
    keeps answering the shop's own messages. Returns it as stored; a retry of the
    same id returns the first."""
    client_id, text = _id_and_text(payload, _longest(forwarded))
    shop_login = repository.user_for_retailer(db, retailer_id)
    if shop_login is None:
        raise NoSuchChat("that shop is not on OrderWise")
    stored = repository.save_message(db, shop_login.id, retailer_id, "out", text, client_id=client_id,
                                     distributor_id=distributor_id, author_id=distributor_id, forwarded=forwarded)
    _show_live(session.publish_chat, shop_login.id, stored)
    return stored


def accept_peer_message(db: Session, sender_id: int, recipient_id: int, payload: dict,
                        forwarded: bool = False) -> PeerMessage:
    """A message from one distributor to another. Returns it as stored; a retry of
    the same id returns the first."""
    client_id, text = _id_and_text(payload, _longest(forwarded))
    if recipient_id == sender_id:
        raise BadMessage("you can't send a message to yourself")
    if repository.distributor_contact(db, recipient_id) is None:
        raise NoSuchChat("that distributor is not on OrderWise")
    stored = repository.save_peer_message(db, sender_id, recipient_id, text, client_id, forwarded=forwarded)
    _show_live(session.publish_peer, stored)
    return stored


def accept_note(db: Session, user_id: int, payload: dict, forwarded: bool = False) -> AssistantMessage:
    """A message the login writes in its own assistant chat. Stored, shown live in its
    other tabs, and queued for the assistant (a forwarded one is only kept). A retry
    of the same id returns the first and is not queued again."""
    client_id, text = _id_and_text(payload, _longest(forwarded))
    stored, new = repository.save_assistant_message(db, user_id, "in", text, client_id, forwarded=forwarded)
    if not new:
        return stored
    _show_live(session.publish_assistant, user_id, stored)
    if not forwarded:
        process_note.delay(user_id, stored.id, text)
    return stored


def forward(db: Session, user_id: int, role: str, kind: str, message_id: int, targets: list[ChatRef],
            forward_id: str) -> int:
    """Send a copy of one message from this login's chats into up to MAX_FORWARD_TO
    others, each marked as forwarded. `forward_id` is the app's id for this forward:
    a retry stores nothing twice. Returns how many chats it went to."""
    text = repository.visible_text(db, user_id, kind, message_id)
    if text is None:
        raise NoSuchChat("that message isn't in your chats")
    unique = list({(t.kind, t.id): t for t in targets}.values())
    if not unique:
        raise BadMessage("pick a chat to forward to")
    if len(unique) > MAX_FORWARD_TO:
        raise BadMessage(f"forward to at most {MAX_FORWARD_TO} chats at once")
    if not _CLIENT_ID.fullmatch(forward_id or "") or len(forward_id) > 60:
        raise BadMessage("id must be 8-60 letters, digits, - or _ (a UUID works)")
    for n, target in enumerate(unique):
        payload = {"id": f"{forward_id}-{n}", "text": text}
        if target.kind == "assistant":
            accept_note(db, user_id, payload, forwarded=True)
        elif target.id is None:
            raise BadMessage("say which chat to forward to")
        elif role == "retailer" and target.kind == "distributor":
            accept_message(db, user_id, {**payload, "distributor_id": target.id}, forwarded=True)
        elif role == "distributor" and target.kind == "shop":
            accept_from_distributor(db, user_id, target.id, payload, forwarded=True)
        elif role == "distributor" and target.kind == "distributor":
            accept_peer_message(db, user_id, target.id, payload, forwarded=True)
        else:
            raise BadMessage("you can't forward to that chat")
    return len(unique)


def _show_live(publish, *args) -> None:
    """The message is stored, so a failed live push only means the other side sees it
    on its next load: log it, don't fail the send."""
    try:
        publish(*args)
    except Exception:
        log.warning("stored, but not pushed live", exc_info=True)
