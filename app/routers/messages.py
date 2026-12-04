"""In-app chat routes (Unaiza). PRESENTATION layer.

    GET  /messages      the logged-in retailer's chat history
    POST /messages      send one message (when the WebSocket isn't open)
    WS   /messages/ws   send and receive live

Only: check the login, parse the request, call app.messaging and answer fast. No
business rules, no SQL and no Redis here: the agent's work is queued, and its
replies arrive on the WebSocket as they are written.

WebSocket protocol (JSON frames). The token goes in the first frame, not the URL,
so it never lands in server logs:
    app -> {"type": "auth", "token": "<login token>"}
    api -> {"type": "ready"}                                   then, any number of times:
    app -> {"type": "send", "id": "<uuid>", "text": "2 carton surf chahiye"}
    api -> {"type": "ack", "id": "<uuid>", "message": ChatMessage}
    api -> {"type": "message", "message": ChatMessage}          each new message, both directions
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
from app.messaging.ingest import BadMessage, accept_message
from app.messaging.service import chat_events, chat_history
from app.messaging.types import ChatMessage

log = logging.getLogger("orderwise.messaging")

router = APIRouter(prefix="/messages", tags=["messages"])

AUTH_TIMEOUT = 10        # seconds the app has to send its auth frame
NOT_LOGGED_IN = 4401     # WebSocket close codes (4000-4999 are the app's own)
NOT_A_RETAILER = 4403


class SendRequest(BaseModel):
    id: str = Field(description="The app's id for this message (e.g. a UUID); a retry sends the same id")
    text: str = Field(description="The message as typed")


@router.get("", response_model=list[ChatMessage])
def history(before: Optional[int] = Query(None, ge=1, description="Only messages older than this id"),
            limit: int = Query(50, ge=1, le=200),
            user=Depends(require_role("retailer")), db: Session = Depends(get_db)):
    """The chat so far, oldest first. Page back with `before` = the oldest id shown."""
    return chat_history(db, user.id, before, limit)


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
    user_id = await _authenticate(ws)
    if user_id is None:
        return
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
            if kind == "send":
                try:
                    stored = await run_in_threadpool(_accept, user_id, frame)
                except BadMessage as exc:
                    await send_json({"type": "error", "id": frame.get("id"), "error": str(exc)})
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


async def _authenticate(ws: WebSocket) -> Optional[int]:
    """The retailer's user id from the first frame, or None after closing the socket."""
    try:
        frame = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=AUTH_TIMEOUT))
        token = frame.get("token") if isinstance(frame, dict) and frame.get("type") == "auth" else None
    except (asyncio.TimeoutError, ValueError, WebSocketDisconnect):
        token = None
    user = await run_in_threadpool(_user, token) if token else None
    if user is None:
        await ws.close(code=NOT_LOGGED_IN, reason="Not logged in")
        return None
    if user[1] != "retailer":
        await ws.close(code=NOT_A_RETAILER, reason="The chat is for retailers")
        return None
    return user[0]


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
