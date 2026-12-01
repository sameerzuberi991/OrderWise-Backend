"""app.messaging.sender: messages are stored in the retailer's chat and published live;
capture() keeps /dev/simulate's replies out of the chat."""
import json

import pytest
from sqlalchemy import select

from app.messaging import repository, sender, session
from app.messaging.sender import capture, send_message
from app.models import Message, User

RETAILER = "923001111111"


def login(db) -> User:
    return db.scalar(select(User).where(User.phone == RETAILER))


def test_a_message_is_stored_as_outgoing_in_the_shops_chat(db, real_send):
    user = login(db)
    result = send_message(user.id, "Aap ka order:", db=db)
    assert result.ok and result.provider == "app"
    row = db.get(Message, int(result.message_id))
    assert (row.user_id, row.retailer_id, row.direction, row.body) == (
        user.id, repository.retailer_for_user(db, user.id).id, "out", "Aap ka order:")


def test_it_is_published_to_the_logins_channel(db, real_send, fake_redis):
    user = login(db)
    listener = fake_redis.pubsub()
    listener.subscribe(session.chat_channel(user.id))
    listener.get_message(timeout=1)   # the subscribe confirmation
    send_message(user.id, "Salam", db=db)
    event = json.loads(listener.get_message(timeout=1)["data"])
    assert event["type"] == "message"
    assert (event["message"]["direction"], event["message"]["text"]) == ("out", "Salam")


def test_without_a_session_it_opens_its_own(db, real_send):
    user = login(db)
    result = send_message(user.id, "from the reminder job")
    assert result.ok
    db.expire_all()
    assert db.get(Message, int(result.message_id)).body == "from the reminder job"


def test_a_failed_store_is_a_failed_result_not_an_exception(db, real_send, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("database unreachable")
    monkeypatch.setattr(repository, "save_message", broken)
    result = send_message(login(db).id, "hi", db=db)
    assert not result.ok and "database unreachable" in result.error


def test_text_is_required():
    with pytest.raises(ValueError):
        send_message(1, "  ")


def test_captured_messages_stay_out_of_the_chat_and_capture_ends_with_the_block(db, real_send):
    user = login(db)
    with capture() as sent:
        assert send_message(user.id, "simulated", db=db).ok
    send_message(user.id, "after", db=db)
    assert [m["text"] for m in sent] == ["simulated"]
    assert [m.text for m in repository.messages_for_user(db, user.id)] == ["after"]


def test_tests_capture_sends_by_default(outbox):
    send_message(7, "hello")
    assert outbox == sender.outbox and [(m["user_id"], m["text"]) for m in outbox] == [(7, "hello")]
