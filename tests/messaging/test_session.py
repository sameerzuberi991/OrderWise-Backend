"""app.messaging.session against an in-memory Redis (the fake_redis fixture in conftest.py)."""
import json
from datetime import datetime, timezone

from app.contracts import Language
from app.messaging.session import (CONV_TTL, SEEN_TTL, chat_channel, claim_decision, forget_seen, load_session,
                                   mark_seen, publish, release_decision, save_session)
from app.messaging.types import ConversationState, Stage

USER = 7   # an app login (users.id)


# ---------------------------------------------------------------- conv:{user_id}
def test_a_login_with_no_session_gets_a_fresh_one():
    assert load_session(USER) == ConversationState()


def test_a_saved_session_loads_back_unchanged(fake_redis):
    state = ConversationState(stage=Stage.awaiting_confirm, language=Language.mixed,
                              last_inbound_at=datetime(2026, 11, 30, 9, tzinfo=timezone.utc))
    save_session(USER, state)
    assert load_session(USER) == state
    assert fake_redis.exists(f"conv:{USER}")


def test_sessions_are_kept_apart_by_login():
    save_session(USER, ConversationState(stage=Stage.menu))
    assert load_session(8) == ConversationState()


def test_a_session_lasts_24_hours_and_every_save_starts_them_again(fake_redis):
    key = f"conv:{USER}"
    save_session(USER, ConversationState())
    assert CONV_TTL == 24 * 60 * 60
    assert CONV_TTL - 5 <= fake_redis.ttl(key) <= CONV_TTL
    fake_redis.expire(key, 60)                      # nearly expired ...
    save_session(USER, ConversationState(stage=Stage.menu))
    assert fake_redis.ttl(key) > CONV_TTL - 5       # ... and a save renews the full 24 hours


def test_an_unreadable_stored_session_is_replaced_by_a_fresh_one(fake_redis):
    fake_redis.set(f"conv:{USER}", '{"stage": "a-stage-that-no-longer-exists"}')
    assert load_session(USER) == ConversationState()


# ---------------------------------------------------------------- seen:{user_id}:{message_id}
def test_a_message_id_is_new_once_and_a_repeat_after_that():
    assert mark_seen("7:msg-A") is True
    assert mark_seen("7:msg-A") is False
    assert mark_seen("7:msg-B") is True


def test_a_seen_message_id_is_remembered_for_48_hours(fake_redis):
    mark_seen("7:msg-A")
    assert SEEN_TTL == 48 * 60 * 60
    assert SEEN_TTL - 5 <= fake_redis.ttl("seen:7:msg-A") <= SEEN_TTL


def test_a_forgotten_message_id_counts_as_new_again():
    mark_seen("7:msg-A")
    forget_seen("7:msg-A")
    assert mark_seen("7:msg-A") is True
    forget_seen("7:never-seen")  # forgetting an unknown id is harmless


# ---------------------------------------------------------------- placed:{trace_id}
def test_a_quote_is_claimed_once_for_a_day(fake_redis):
    assert claim_decision("trace-1") is True
    assert claim_decision("trace-1") is False
    assert claim_decision("trace-2") is True
    assert 0 < fake_redis.ttl("placed:trace-1") <= CONV_TTL


def test_a_released_quote_can_be_claimed_again():
    claim_decision("trace-1")
    release_decision("trace-1")
    assert claim_decision("trace-1") is True


# ---------------------------------------------------------------- chat:{user_id}
def test_an_event_is_published_on_the_logins_channel_only(fake_redis):
    mine, theirs = fake_redis.pubsub(), fake_redis.pubsub()
    mine.subscribe(chat_channel(USER))
    theirs.subscribe(chat_channel(8))
    mine.get_message(timeout=1)
    theirs.get_message(timeout=1)
    publish(USER, {"type": "message", "message": {"text": "hi"}})
    assert json.loads(mine.get_message(timeout=1)["data"]) == {"type": "message", "message": {"text": "hi"}}
    assert theirs.get_message(timeout=0.2) is None


def test_publishing_with_nobody_listening_is_fine():
    publish(USER, {"type": "message"})
