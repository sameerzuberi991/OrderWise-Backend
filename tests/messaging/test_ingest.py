"""app.messaging.ingest: a message from the app is checked, stored once, shown on the
retailer's other tabs and queued; a retried send is not queued twice."""
import json

import pytest
from sqlalchemy import func, select

from app.messaging import session
from app.messaging.ingest import MAX_TEXT, BadMessage, accept_message, parse_inbound
from app.messaging.types import InboundMessage
from app.models import Message, User

RETAILER = "923001111111"
ID = "6b3a1f6e-0c4b-4b9e-9a51-1f8c2d7e5a10"


def login(db) -> User:
    return db.scalar(select(User).where(User.phone == RETAILER))


# ---------------------------------------------------------------- parse_inbound (pure)
def test_a_message_is_read_with_its_id_and_trimmed_text():
    msg = parse_inbound({"id": ID, "text": "  2 carton surf chahiye  "}, user_id=7)
    assert (msg.message_id, msg.user_id, msg.text) == (ID, 7, "2 carton surf chahiye")
    assert msg.ts.tzinfo is not None


@pytest.mark.parametrize("payload,problem", [
    ({"id": ID, "text": "   "}, "empty"),
    ({"id": ID, "text": "x" * (MAX_TEXT + 1)}, "longer"),
    ({"text": "hi"}, "id must be"),
    ({"id": "a b c d e f g h", "text": "hi"}, "id must be"),
    ({"id": "short", "text": "hi"}, "id must be"),
    (["not", "an", "object"], "JSON object"),
])
def test_a_message_that_cannot_be_taken_says_why(payload, problem):
    with pytest.raises(BadMessage, match=problem):
        parse_inbound(payload, user_id=7)


# ---------------------------------------------------------------- accept_message (database, Redis, queue)
def test_a_new_message_is_stored_shown_and_queued_once(db, queued, fake_redis):
    user = login(db)
    listener = fake_redis.pubsub()
    listener.subscribe(session.chat_channel(user.id))
    listener.get_message(timeout=1)

    stored = accept_message(db, user.id, {"id": ID, "text": "2 carton surf chahiye"})
    assert (stored.direction, stored.text, stored.client_id) == ("in", "2 carton surf chahiye", ID)
    event = json.loads(listener.get_message(timeout=1)["data"])
    assert event == {"type": "message", "message": stored.model_dump(mode="json")}
    [payload] = queued
    assert InboundMessage.model_validate(payload).model_dump() == {**InboundMessage.model_validate(payload).model_dump(),
                                                                    "message_id": ID, "user_id": user.id,
                                                                    "text": "2 carton surf chahiye"}


def test_a_retried_send_comes_back_as_the_same_message_and_is_not_queued_again(db, queued):
    user = login(db)
    first = accept_message(db, user.id, {"id": ID, "text": "2 carton surf chahiye"})
    again = accept_message(db, user.id, {"id": ID, "text": "2 carton surf chahiye"})
    assert again.id == first.id and len(queued) == 1
    assert db.scalar(select(func.count()).select_from(Message).where(Message.user_id == user.id)) == 1


def test_a_message_that_cannot_be_queued_is_stored_and_its_retry_is_queued(db, monkeypatch):
    from types import SimpleNamespace
    from app.messaging import ingest
    user = login(db)
    sent = []

    def broker_down(payload):
        raise ConnectionError("no broker")
    monkeypatch.setattr(ingest, "process_inbound", SimpleNamespace(delay=broker_down))
    with pytest.raises(ConnectionError):
        accept_message(db, user.id, {"id": ID, "text": "haan"})
    monkeypatch.setattr(ingest, "process_inbound", SimpleNamespace(delay=sent.append))
    stored = accept_message(db, user.id, {"id": ID, "text": "haan"})
    assert len(sent) == 1 and stored.text == "haan"
    assert db.scalar(select(func.count()).select_from(Message).where(Message.user_id == user.id)) == 1


def test_two_logins_may_use_the_same_id(db, queued):
    first = login(db)
    second = db.scalar(select(User).where(User.phone == "923002222222"))
    accept_message(db, first.id, {"id": ID, "text": "salam"})
    accept_message(db, second.id, {"id": ID, "text": "salam"})
    assert len(queued) == 2
