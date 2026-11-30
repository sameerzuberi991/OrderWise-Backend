"""app.whatsapp.session against an in-memory Redis (the fake_redis fixture in conftest.py)."""
from datetime import datetime, timezone

from app.contracts import Language
from app.whatsapp.session import (CONV_TTL, SEEN_TTL, claim_decision, forget_seen, load_session, mark_seen,
                                  release_decision, save_session)
from app.whatsapp.types import ConversationState, Stage

PHONE = "923001111111"


# ---------------------------------------------------------------- wa:conv:{phone}
def test_a_phone_with_no_session_gets_a_fresh_one():
    assert load_session(PHONE) == ConversationState()


def test_a_saved_session_loads_back_unchanged(fake_redis):
    state = ConversationState(stage=Stage.awaiting_confirm, language=Language.mixed,
                              last_inbound_at=datetime(2026, 11, 30, 9, tzinfo=timezone.utc))
    save_session(PHONE, state)
    assert load_session(PHONE) == state
    assert fake_redis.exists(f"wa:conv:{PHONE}")


def test_sessions_are_kept_apart_by_phone():
    save_session(PHONE, ConversationState(stage=Stage.menu))
    assert load_session("923002222222") == ConversationState()


def test_a_session_lasts_24_hours_and_every_save_starts_them_again(fake_redis):
    key = f"wa:conv:{PHONE}"
    save_session(PHONE, ConversationState())
    assert CONV_TTL == 24 * 60 * 60
    assert CONV_TTL - 5 <= fake_redis.ttl(key) <= CONV_TTL
    fake_redis.expire(key, 60)                      # nearly expired ...
    save_session(PHONE, ConversationState(stage=Stage.menu))
    assert fake_redis.ttl(key) > CONV_TTL - 5       # ... and a save renews the full 24 hours


def test_an_unreadable_stored_session_is_replaced_by_a_fresh_one(fake_redis):
    fake_redis.set(f"wa:conv:{PHONE}", '{"stage": "a-stage-that-no-longer-exists"}')
    assert load_session(PHONE) == ConversationState()


# ---------------------------------------------------------------- wa:seen:{wamid}
def test_a_message_id_is_new_once_and_a_repeat_after_that():
    assert mark_seen("wamid.A") is True
    assert mark_seen("wamid.A") is False
    assert mark_seen("wamid.B") is True


def test_a_seen_message_id_is_remembered_for_48_hours(fake_redis):
    mark_seen("wamid.A")
    assert SEEN_TTL == 48 * 60 * 60
    assert SEEN_TTL - 5 <= fake_redis.ttl("wa:seen:wamid.A") <= SEEN_TTL


def test_a_forgotten_message_id_counts_as_new_again():
    mark_seen("wamid.A")
    forget_seen("wamid.A")
    assert mark_seen("wamid.A") is True
    forget_seen("wamid.never-seen")  # forgetting an unknown id is harmless


# ---------------------------------------------------------------- wa:placed:{trace_id}
def test_a_quote_is_claimed_once_for_a_day(fake_redis):
    assert claim_decision("trace-1") is True
    assert claim_decision("trace-1") is False
    assert claim_decision("trace-2") is True
    assert 0 < fake_redis.ttl("wa:placed:trace-1") <= CONV_TTL


def test_a_released_quote_can_be_claimed_again():
    claim_decision("trace-1")
    release_decision("trace-1")
    assert claim_decision("trace-1") is True
