"""In-app chat routes (Unaiza). PRESENTATION layer.

A shop picks a distributor and chats with them; the ordering agent answers for that
distributor, and the distributor can read the chat and write in it too. Distributors
also chat with each other (people only, no agent).

    Retailer:
    GET  /messages/distributors        find a distributor by name or number (?q=)
    GET  /messages/distributors/{id}   one distributor
    GET  /messages/conversations       the shop's chats, latest first, with the last message
    GET  /messages?distributor_id=     the chat with one distributor (none = the house distributor)
    POST /messages                     send one message (when the WebSocket isn't open)
    WS   /messages/ws                  send and receive live, every chat on one socket
    Distributor:
    GET  /messages/inbox               their chats with shops, latest first
    GET  /messages/inbox/{retailer_id} one shop's chat
    POST /messages/inbox/{retailer_id} write in that chat themselves
    GET  /messages/retailers           find a shop by name, area or number (?q=)
    GET  /messages/retailers/{id}      one shop
    GET  /messages/distributors        find another distributor (?q=), as above
    GET  /messages/peers               their chats with other distributors, latest first
    GET  /messages/peers/{id}          one of those chats
    POST /messages/peers/{id}          send a message in it
    POST /messages/peers/{id}/read     they have the chat open: its messages are read
    WS   /messages/ws                  receive live (they send with the POSTs above)
    Both:
    GET  /messages/assistant           their own assistant chat: notes, reminders, answers
    POST /messages/assistant           write a note (the assistant answers reminders and questions)
    GET  /messages/marks               the messages they starred or pinned
    PUT  /messages/marks/{kind}/{id}   star or pin one (or undo it); only they see it
    POST /messages/forward             send a copy of a message into up to 5 of their chats

Only: check the login, parse the request, call app.messaging and answer fast. No
business rules, no SQL and no Redis here: the agent's work is queued, and its
replies arrive on the WebSocket as they are written.

WebSocket protocol (JSON frames). The token goes in the first frame, not the URL,
so it never lands in server logs. Every message carries its distributor_id:
    app -> {"type": "auth", "token": "<login token>"}
    api -> {"type": "ready"}                                   then, any number of times:
    app -> {"type": "send", "id": "<uuid>", "text": "2 carton surf chahiye", "distributor_id": 5}   (shops)
    api -> {"type": "ack", "id": "<uuid>", "message": ChatMessage}
    api -> {"type": "message", "message": ChatMessage}          each new message in a shop's chat, both sides
    api -> {"type": "direct", "message": PeerMessage}           each new message between distributors
    api -> {"type": "read", "by": <distributor id>, "up_to": <id>}   they read your messages up to that id
    api -> {"type": "assistant", "message": AssistantMessage}  each new message in their assistant chat
    api -> {"type": "error", "id": "<uuid or null>", "error": "..."}
    app -> {"type": "ping"}   api -> {"type": "pong"}
"""
import asyncio
import json
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db import SessionLocal, get_db
from app.deps import require_role, user_for_token
from app.messaging.assistant import assistant_thread
from app.messaging.ingest import (BadMessage, NoSuchChat, accept_from_distributor, accept_message, accept_note,
                                  accept_peer_message, forward)
from app.messaging.service import (chat_events, chat_history, conversations, distributor_contact, distributor_inbox,
                                   distributor_thread, find_distributors, find_shops, mark_message, marks, peer_chats,
                                   peer_thread, read_peer_chat, shop_contact)
from app.messaging.types import (AssistantMessage, ChatMessage, ChatRef, Contact, Conversation, InboxEntry,
                                 MarkedMessage, MessageKind, PeerChat, PeerMessage, ShopContact)

log = logging.getLogger("orderwise.messaging")

router = APIRouter(prefix="/messages", tags=["messages"])

AUTH_TIMEOUT = 10        # seconds the app has to send its auth frame
NOT_LOGGED_IN = 4401     # WebSocket close codes (4000-4999 are the app's own)
NOT_ALLOWED = 4403       # a login with no chat (neither a shop nor a distributor)
CHAT_ROLES = ("retailer", "distributor")


class SendRequest(BaseModel):
    id: str = Field(description="The app's id for this message (e.g. a UUID); a retry sends the same id")
    text: str = Field(description="The message as typed")
    distributor_id: Optional[int] = Field(None, description="Who the chat is with (GET /messages/distributors); "
                                                            "none = the house distributor")


class WriteRequest(BaseModel):
    id: str = Field(description="The app's id for this message (e.g. a UUID); a retry sends the same id")
    text: str = Field(description="The message as typed")


class ReadReceipt(BaseModel):
    read_up_to: Optional[int] = Field(description="The newest message marked read; null when nothing was unread")


class MarkChange(BaseModel):
    starred: Optional[bool] = Field(None, description="true to star, false to unstar; leave out to keep it as it is")
    pinned: Optional[bool] = Field(None, description="true to pin, false to unpin; leave out to keep it as it is")


class ForwardRequest(BaseModel):
    id: str = Field(description="The app's id for this forward (e.g. a UUID); a retry sends the same id")
    kind: MessageKind = Field(description="Where the message is: shop (a shop's chat), peer (between distributors) "
                                          "or assistant")
    message_id: int
    to: list[ChatRef] = Field(description="The chats to send it to, as the chat list names them")


class Forwarded(BaseModel):
    sent: int = Field(description="How many chats it went to")


def _sent(accept, *args):
    """Run one of ingest's accept_* functions: 404 for a chat that doesn't exist, 422 for a bad message."""
    try:
        return accept(*args)
    except NoSuchChat as exc:
        raise HTTPException(404, str(exc))
    except BadMessage as exc:
        raise HTTPException(422, str(exc))


@router.get("", response_model=list[ChatMessage])
def history(distributor_id: Optional[int] = Query(None, ge=1, description="The chat with this distributor"),
            before: Optional[int] = Query(None, ge=1, description="Only messages older than this id"),
            limit: int = Query(50, ge=1, le=200),
            user=Depends(require_role("retailer")), db: Session = Depends(get_db)):
    """The chat with one distributor so far, oldest first. Page back with `before` = the oldest id shown."""
    return chat_history(db, user.id, before, limit, distributor_id)


@router.get("/conversations", response_model=list[Conversation])
def my_conversations(user=Depends(require_role("retailer")), db: Session = Depends(get_db)):
    """The distributors this shop has chatted with, the latest chat first, each with its last message."""
    return conversations(db, user.id)


@router.get("/distributors", response_model=list[Contact])
def search_distributors(q: str = Query("", max_length=100, description="Part of a name or a phone number"),
                        user=Depends(require_role(*CHAT_ROLES)), db: Session = Depends(get_db)):
    """Distributors to chat with, by name or number. Empty `q` lists them all; a
    distributor never finds themselves."""
    return find_distributors(db, q, exclude=user.id if user.role == "distributor" else None)


@router.get("/distributors/{distributor_id}", response_model=Contact)
def one_distributor(distributor_id: int, user=Depends(require_role(*CHAT_ROLES)), db: Session = Depends(get_db)):
    contact = distributor_contact(db, distributor_id)
    if contact is None:
        raise HTTPException(404, "That distributor is not on OrderWise")
    return contact


# ---------------------------------------------------------------- a distributor's chats with shops
@router.get("/inbox", response_model=list[InboxEntry])
def inbox(user=Depends(require_role("distributor")), db: Session = Depends(get_db)):
    """The shops chatting with this distributor, the latest chat first. The agent answers
    them; the distributor reads, and can write too."""
    return distributor_inbox(db, user.id)


@router.get("/inbox/{retailer_id}", response_model=list[ChatMessage])
def inbox_thread(retailer_id: int,
                 before: Optional[int] = Query(None, ge=1, description="Only messages older than this id"),
                 limit: int = Query(50, ge=1, le=200),
                 user=Depends(require_role("distributor")), db: Session = Depends(get_db)):
    """One shop's chat with this distributor, oldest first."""
    return distributor_thread(db, user.id, retailer_id, before, limit)


@router.post("/inbox/{retailer_id}", response_model=ChatMessage, status_code=201)
def write_to_shop(retailer_id: int, body: WriteRequest, user=Depends(require_role("distributor")),
                  db: Session = Depends(get_db)):
    """The distributor writes in a shop's chat. It shows live in the shop's app; the
    assistant keeps answering the shop's own messages."""
    return _sent(accept_from_distributor, db, user.id, retailer_id, body.model_dump())


@router.get("/retailers", response_model=list[ShopContact])
def search_shops(q: str = Query("", max_length=100, description="Part of a name, an area or a phone number"),
                 user=Depends(require_role("distributor")), db: Session = Depends(get_db)):
    """Shops a distributor can chat with (they have an app login). Empty `q` lists them all."""
    return find_shops(db, q)


@router.get("/retailers/{retailer_id}", response_model=ShopContact)
def one_shop(retailer_id: int, user=Depends(require_role("distributor")), db: Session = Depends(get_db)):
    contact = shop_contact(db, retailer_id)
    if contact is None:
        raise HTTPException(404, "That shop is not on OrderWise")
    return contact


# ---------------------------------------------------------------- distributor to distributor
@router.get("/peers", response_model=list[PeerChat])
def my_peer_chats(user=Depends(require_role("distributor")), db: Session = Depends(get_db)):
    """This distributor's chats with other distributors, the latest first."""
    return peer_chats(db, user.id)


@router.get("/peers/{distributor_id}", response_model=list[PeerMessage])
def peer_history(distributor_id: int,
                 before: Optional[int] = Query(None, ge=1, description="Only messages older than this id"),
                 limit: int = Query(50, ge=1, le=200),
                 user=Depends(require_role("distributor")), db: Session = Depends(get_db)):
    """The chat with one other distributor, oldest first."""
    return peer_thread(db, user.id, distributor_id, before, limit)


@router.post("/peers/{distributor_id}", response_model=PeerMessage, status_code=201)
def send_to_peer(distributor_id: int, body: WriteRequest, user=Depends(require_role("distributor")),
                 db: Session = Depends(get_db)):
    """Send a message to another distributor. It shows live in their app."""
    return _sent(accept_peer_message, db, user.id, distributor_id, body.model_dump())


@router.post("/peers/{distributor_id}/read", response_model=ReadReceipt)
def mark_peer_chat_read(distributor_id: int, user=Depends(require_role("distributor")),
                        db: Session = Depends(get_db)):
    """The distributor has this chat open: what the other one sent is now read (their ticks turn blue)."""
    return ReadReceipt(read_up_to=read_peer_chat(db, user.id, distributor_id))


# ---------------------------------------------------------------- everyone: the assistant chat, stars, pins, forwarding
@router.get("/assistant", response_model=list[AssistantMessage])
def my_assistant_chat(before: Optional[int] = Query(None, ge=1, description="Only messages older than this id"),
                      limit: int = Query(50, ge=1, le=200),
                      user=Depends(require_role(*CHAT_ROLES)), db: Session = Depends(get_db)):
    """The login's own chat with its assistant, oldest first. Only they see it."""
    return assistant_thread(db, user.id, before, limit)


@router.post("/assistant", response_model=AssistantMessage, status_code=201)
def write_note(body: WriteRequest, user=Depends(require_role(*CHAT_ROLES)), db: Session = Depends(get_db)):
    """Keep a note. A note asking to be reminded, "my reminders" or a question gets an
    answer from the assistant, which arrives on the WebSocket (and in GET /messages/assistant)."""
    return _sent(accept_note, db, user.id, body.model_dump())


@router.get("/marks", response_model=list[MarkedMessage])
def my_marks(user=Depends(require_role(*CHAT_ROLES)), db: Session = Depends(get_db)):
    """The messages this login starred or pinned in any of its chats, the latest first."""
    return marks(db, user.id)


@router.put("/marks/{kind}/{message_id}", response_model=MarkedMessage)
def change_mark(kind: MessageKind, message_id: int, body: MarkChange, user=Depends(require_role(*CHAT_ROLES)),
                db: Session = Depends(get_db)):
    """Star or pin a message, or undo it. Only this login sees its stars and pins; a
    chat keeps 3 pins, so a fourth unpins the oldest."""
    marked = mark_message(db, user.id, kind, message_id, body.starred, body.pinned)
    if marked is None:
        raise HTTPException(404, "That message isn't in your chats")
    return marked


@router.post("/forward", response_model=Forwarded)
def forward_message(body: ForwardRequest, user=Depends(require_role(*CHAT_ROLES)), db: Session = Depends(get_db)):
    """Send a copy of a message into other chats, marked as forwarded. Forwarded into a
    chat with a distributor, a shop's message is answered by the assistant as usual."""
    return Forwarded(sent=_sent(forward, db, user.id, user.role, body.kind, body.message_id, body.to, body.id))


@router.post("", response_model=ChatMessage, status_code=202)
def send(body: SendRequest, user=Depends(require_role("retailer")), db: Session = Depends(get_db)):
    """Send a message. 202: it is stored and queued; the agent's reply arrives on the
    WebSocket, or in GET /messages."""
    try:
        return accept_message(db, user.id, body.model_dump())
    except BadMessage as exc:
        raise HTTPException(422, str(exc))


@router.websocket("/ws")
async def chat_socket(ws: WebSocket):
    await ws.accept()
    login = await _authenticate(ws)
    if login is None:
        return
    user_id, role = login
    lock = asyncio.Lock()

    async def send_json(frame: dict) -> None:
        async with lock:   # the reader and the forwarder both write to this socket
            await ws.send_json(frame)

    subscribed = asyncio.Event()
    forward = asyncio.create_task(_forward(user_id, send_json, subscribed))
    try:
        await asyncio.wait_for(subscribed.wait(), timeout=5)
        await send_json({"type": "ready"})
        while True:
            try:
                frame = json.loads(await ws.receive_text())
            except ValueError:
                await send_json({"type": "error", "id": None, "error": "frames are JSON objects"})
                continue
            kind = frame.get("type") if isinstance(frame, dict) else None
            if kind == "send" and role != "retailer":
                await send_json({"type": "error", "id": frame.get("id"),
                                 "error": "distributors send with POST /messages/inbox/{id} or /messages/peers/{id}"})
            elif kind == "send":
                try:
                    stored = await run_in_threadpool(_accept, user_id, frame)
                except BadMessage as exc:
                    await send_json({"type": "error", "id": frame.get("id"), "error": str(exc)})
                    continue
                except Exception:   # the database or Redis failed: say so, so the app offers a retry
                    log.exception("message from user %s not accepted", user_id)
                    await send_json({"type": "error", "id": frame.get("id"),
                                     "error": "The message could not be sent. Try again."})
                    continue
                await send_json({"type": "ack", "id": frame.get("id"), "message": stored.model_dump(mode="json")})
            elif kind == "ping":
                await send_json({"type": "pong"})
            else:
                await send_json({"type": "error", "id": None, "error": f"unknown frame type {kind!r}"})
    except (WebSocketDisconnect, asyncio.TimeoutError):
        pass
    finally:
        forward.cancel()


async def _authenticate(ws: WebSocket) -> Optional[tuple[int, str]]:
    """The login's (user id, role) from the first frame, or None after closing the socket."""
    try:
        frame = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=AUTH_TIMEOUT))
        token = frame.get("token") if isinstance(frame, dict) and frame.get("type") == "auth" else None
    except (asyncio.TimeoutError, ValueError, WebSocketDisconnect):
        token = None
    user = await run_in_threadpool(_user, token) if token else None
    if user is None:
        await ws.close(code=NOT_LOGGED_IN, reason="Not logged in")
        return None
    if user[1] not in CHAT_ROLES:
        await ws.close(code=NOT_ALLOWED, reason="This login has no chat")
        return None
    return user


def _user(token: str) -> Optional[tuple[int, str]]:
    with SessionLocal() as db:
        user = user_for_token(db, token)
        return (user.id, user.role) if user else None


def _accept(user_id: int, frame: dict) -> ChatMessage:
    with SessionLocal() as db:   # one short session per message, not one held for the socket's life
        return accept_message(db, user_id, frame)


async def _forward(user_id: int, send_json, subscribed: asyncio.Event) -> None:
    """Every message written to this login's chat, from any process, down the socket."""
    try:
        async for event in chat_events(user_id, on_subscribed=subscribed.set):
            await send_json(event)
    except asyncio.CancelledError:
        raise
    except Exception:   # Redis is unreachable: sending still works, replies show on the next history load
        log.warning("live delivery to user %s stopped", user_id, exc_info=True)
        subscribed.set()
