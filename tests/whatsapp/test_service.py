"""Unit tests for app.whatsapp.service. No database or network: the retailer lookup
and Groq are stubbed, Redis is the in-memory one from conftest.py, and everything
else is pure."""
import hashlib
import hmac
import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.contracts import Intent, IntentItem, IntentType, Language
from app.whatsapp import llm, repository, sender, service
from app.whatsapp.service import (NOT_REGISTERED, accept_webhook, handle_inbound, parse_inbound, understand,
                                  verify_signature, verify_subscription)
from app.whatsapp.session import load_session, save_session
from app.whatsapp.types import ConversationState, InboundMessage, Stage, StatusUpdate
from tests.whatsapp import payloads as p

SECRET = "test-app-secret"
BODY = b'{"object":"whatsapp_business_account","entry":[]}'


def sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------- verify_signature
def test_a_signature_made_with_the_app_secret_is_accepted():
    assert verify_signature(BODY, sign(BODY), SECRET)


def test_a_changed_body_or_another_secret_is_rejected():
    assert not verify_signature(BODY + b" ", sign(BODY), SECRET)
    assert not verify_signature(BODY, sign(BODY, "some-other-secret"), SECRET)


def test_a_missing_or_malformed_header_is_rejected():
    digest = sign(BODY).removeprefix("sha256=")
    for header in ("", digest, "sha1=" + digest, "sha256=", "sha256=not-hex", "sha256=é"):
        assert not verify_signature(BODY, header, SECRET), header


def test_nothing_is_accepted_without_an_app_secret():
    # Anyone can compute an HMAC with an empty key, so an unset secret rejects everything.
    assert not verify_signature(BODY, sign(BODY, ""), "")


# ---------------------------------------------------------------- verify_subscription
def test_the_handshake_needs_subscribe_mode_and_our_verify_token():
    assert verify_subscription("subscribe", "orderwise-verify", "orderwise-verify")
    assert not verify_subscription("subscribe", "wrong-token", "orderwise-verify")
    assert not verify_subscription("unsubscribe", "orderwise-verify", "orderwise-verify")
    assert not verify_subscription(None, None, "orderwise-verify")


def test_the_handshake_is_refused_when_no_verify_token_is_configured():
    assert not verify_subscription("subscribe", "", "")


# ---------------------------------------------------------------- parse_inbound (pure)
def test_a_text_message_is_parsed_with_a_normalised_phone_and_utc_time():
    [message] = parse_inbound(p.webhook(messages=[p.text("  Bhai 2 carton surf excel 1kg chahiye  ")]))
    assert message == InboundMessage(wamid="wamid.IN1", from_phone=p.RETAILER,
                                     text="Bhai 2 carton surf excel 1kg chahiye",
                                     ts=datetime.fromtimestamp(int(p.SENT_AT), tz=timezone.utc))


def test_status_updates_are_parsed_with_the_error_when_one_failed():
    failed = p.status("failed", wamid="wamid.OUT2",
                      errors=[{"code": 131047, "title": "Re-engagement message"}])
    delivered, read, fail = parse_inbound(p.webhook(statuses=[p.status("delivered"), p.status("read"), failed]))
    assert (delivered.status, read.status, fail.status) == ("delivered", "read", "failed")
    assert isinstance(delivered, StatusUpdate) and delivered.recipient_phone == p.RETAILER
    assert delivered.error is None
    assert fail.error == "131047: Re-engagement message"


def test_echoes_of_our_own_number_are_dropped():
    assert parse_inbound(p.webhook(messages=[p.text("our own reply", sender=p.OUR_NUMBER)])) == []
    assert parse_inbound(p.webhook(messages=[p.text("same, written with +", sender="+" + p.OUR_NUMBER)])) == []


def test_other_webhook_fields_are_ignored():
    assert parse_inbound(p.webhook(messages=[p.text("from the business app")], field="smb_message_echoes")) == []


def test_only_text_messages_are_kept():
    found = parse_inbound(p.webhook(messages=[p.image(), p.text("haan", wamid="wamid.IN2")]))
    assert [m.wamid for m in found] == ["wamid.IN2"]


def test_messages_with_no_id_or_only_spaces_are_dropped():
    no_id = p.text("hello")
    del no_id["id"]
    assert parse_inbound(p.webhook(messages=[no_id, p.text("   ", wamid="wamid.IN2")])) == []


def test_every_entry_and_change_is_read_in_order():
    first = p.webhook(messages=[p.text("one", wamid="wamid.1"), p.text("two", wamid="wamid.2")])
    second = p.webhook(messages=[p.text("three", wamid="wamid.3")])
    first["entry"] += second["entry"]
    assert [m.text for m in parse_inbound(first)] == ["one", "two", "three"]


def test_an_empty_or_unrelated_payload_gives_nothing():
    assert parse_inbound({}) == []
    assert parse_inbound({"object": "whatsapp_business_account", "entry": []}) == []
    assert parse_inbound(p.webhook()) == []


def test_a_missing_timestamp_becomes_the_time_it_arrived():
    raw = p.text("hello")
    del raw["timestamp"]
    before = datetime.now(timezone.utc)
    [message] = parse_inbound(p.webhook(messages=[raw]))
    assert before <= message.ts <= datetime.now(timezone.utc)


# ---------------------------------------------------------------- accept_webhook (Redis + queue)
def test_each_new_message_is_queued_once_and_a_retried_delivery_is_not(queued):
    payload = p.webhook(messages=[p.text("2 carton surf", wamid="wamid.A"), p.text("aur 1 peti", wamid="wamid.B")])
    assert [m.wamid for m in accept_webhook(payload)] == ["wamid.A", "wamid.B"]
    assert accept_webhook(payload) == []   # Meta delivering the same payload again
    assert [q["wamid"] for q in queued] == ["wamid.A", "wamid.B"]


def test_the_queued_message_is_plain_json_that_reads_back_unchanged(queued):
    [sent] = accept_webhook(p.webhook(messages=[p.text("2 carton surf")]))
    [payload] = queued
    assert InboundMessage.model_validate(json.loads(json.dumps(payload))) == sent


def test_a_message_that_cannot_be_queued_is_not_marked_seen(monkeypatch, fake_redis):
    def broker_down(_payload):
        raise ConnectionError("Redis is down")
    monkeypatch.setattr(service, "process_inbound", SimpleNamespace(delay=broker_down))
    with pytest.raises(ConnectionError):
        accept_webhook(p.webhook(messages=[p.text("haan", wamid="wamid.X")]))
    assert not fake_redis.exists("wa:seen:wamid.X")   # so Meta's retry is processed


def test_status_updates_are_logged_not_returned(queued, caplog):
    failed = p.status("failed", wamid="wamid.OUT2", errors=[{"code": 131047, "title": "Re-engagement message"}])
    with caplog.at_level(logging.INFO, logger="orderwise.whatsapp"):
        assert accept_webhook(p.webhook(statuses=[p.status("read"), failed])) == []
    assert any(r.levelno == logging.INFO and "wamid.OUT1" in r.getMessage() and "read" in r.getMessage()
               for r in caplog.records)
    assert any(r.levelno == logging.WARNING and "131047: Re-engagement message" in r.getMessage()
               for r in caplog.records)
    assert queued == []


# ---------------------------------------------------------------- handle_inbound (worker side)
SENT = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
SHOP = SimpleNamespace(id=1, name="Al-Madina Store")


def inbound(ts: datetime = SENT, sender_phone: str = p.RETAILER) -> InboundMessage:
    return InboundMessage(wamid="wamid.IN1", from_phone=sender_phone, text="haan", ts=ts)


@pytest.fixture()
def known_shop(monkeypatch):
    """The retailer lookup, stubbed: only p.RETAILER is a retailer."""
    monkeypatch.setattr(repository, "retailer_for_phone", lambda db, phone: SHOP if phone == p.RETAILER else None)


def test_an_unknown_number_is_told_it_is_not_registered_and_nothing_is_stored(known_shop, fake_redis):
    handle_inbound(None, inbound(sender_phone="923009999999"))
    assert [(m["to"], m["text"]) for m in sender.outbox] == [("923009999999", NOT_REGISTERED)]
    assert fake_redis.keys("wa:conv:*") == []


def test_a_retailer_message_opens_the_24_hour_window_and_sends_nothing(known_shop):
    handle_inbound(None, inbound())
    assert load_session(p.RETAILER).last_inbound_at == SENT
    assert sender.outbox == []


def test_an_older_message_processed_late_does_not_move_the_window_back(known_shop):
    handle_inbound(None, inbound(ts=SENT))
    handle_inbound(None, inbound(ts=SENT - timedelta(minutes=5)))
    assert load_session(p.RETAILER).last_inbound_at == SENT


def test_the_rest_of_the_conversation_is_kept(known_shop):
    save_session(p.RETAILER, ConversationState(stage=Stage.awaiting_confirm, language=Language.roman_ur))
    handle_inbound(None, inbound())
    state = load_session(p.RETAILER)
    assert (state.stage, state.language, state.last_inbound_at) == (Stage.awaiting_confirm, Language.roman_ur, SENT)


def test_the_conversation_remembers_the_language_of_the_last_real_message(known_shop):
    handle_inbound(None, inbound())   # Groq is off in tests, so the rules read "haan" as Roman Urdu
    assert load_session(p.RETAILER).language is Language.roman_ur


def test_a_bare_yes_does_not_switch_the_reply_language(known_shop):
    save_session(p.RETAILER, ConversationState(stage=Stage.awaiting_confirm, language=Language.ur))
    handle_inbound(None, inbound())   # "haan": a confirm, in Roman Urdu
    assert load_session(p.RETAILER).language is Language.ur


# ---------------------------------------------------------------- understand (Groq stubbed)
def model_answers(monkeypatch, answer):
    """Stand in for Groq: complete_json returns `answer` (or raises it). Returns the user messages sent."""
    sent = []

    def complete_json(system, user, schema, name):
        sent.append(user)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(llm, "complete_json", complete_json)
    return sent


def test_the_models_answer_becomes_an_intent_with_the_raw_text(monkeypatch):
    model_answers(monkeypatch, {"type": "order", "language": "roman_ur",
                                "items": [{"query": " surf excel 1kg ", "qty": 2, "unit": "carton"}]})
    text = "Bhai 2 carton surf excel 1kg chahiye"
    assert understand(text, ConversationState()) == Intent(
        type=IntentType.order, language=Language.roman_ur, raw_text=text,
        items=[IntentItem(query="surf excel 1kg", qty=Decimal(2), unit="carton")])


def test_items_are_dropped_for_types_that_name_no_products(monkeypatch):
    model_answers(monkeypatch, {"type": "greeting", "language": "roman_ur",
                                "items": [{"query": "surf", "qty": 1, "unit": None}]})
    assert understand("salam", ConversationState()).items == []


def test_a_zero_qty_and_an_unknown_unit_are_cleared_and_empty_queries_dropped(monkeypatch):
    model_answers(monkeypatch, {"type": "order", "language": "en", "items": [
        {"query": "surf", "qty": 0, "unit": "box"}, {"query": "  ", "qty": 2, "unit": "carton"}]})
    [item] = understand("surf", ConversationState()).items
    assert (item.query, item.qty, item.unit) == ("surf", None, None)


def test_the_script_overrules_a_wrong_language_label(monkeypatch):
    model_answers(monkeypatch, {"type": "khata_query", "language": "ur", "items": []})
    assert understand("mera khata kitna hai?", ConversationState()).language is Language.roman_ur
    model_answers(monkeypatch, {"type": "khata_query", "language": "roman_ur", "items": []})
    assert understand("میرا کھاتہ", ConversationState()).language is Language.ur


def test_confirm_counts_only_while_an_order_is_waiting_and_the_model_is_told_the_stage(monkeypatch):
    sent = model_answers(monkeypatch, {"type": "confirm", "language": "roman_ur", "items": []})
    assert understand("haan", ConversationState(stage=Stage.awaiting_confirm)).type is IntentType.confirm
    assert understand("haan", ConversationState()).type is IntentType.other
    assert "awaiting_confirm" in sent[0] and "idle" in sent[1]


def test_when_groq_fails_the_rules_answer(monkeypatch):
    model_answers(monkeypatch, llm.LLMError("timed out"))
    intent = understand("2 carton surf excel", ConversationState())
    assert intent.type is IntentType.order and intent.items[0].query == "surf excel"


@pytest.mark.parametrize("answer", [
    {"type": "buy", "language": "en", "items": []},        # not an intent type
    {"language": "en", "items": []},                       # no type at all
    {"type": "order", "language": "en", "items": [{"query": "surf", "qty": "two", "unit": None}]},
])
def test_an_unusable_answer_also_falls_back_to_the_rules(monkeypatch, answer):
    model_answers(monkeypatch, answer)
    assert understand("2 carton surf excel", ConversationState()).type is IntentType.order
