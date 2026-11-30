"""Unit tests for app.whatsapp.service. No database or network; accept_webhook uses
the in-memory Redis from conftest.py, everything else is pure."""
import hashlib
import hmac
import logging
from datetime import datetime, timezone

from app.whatsapp.service import accept_webhook, parse_inbound, verify_signature, verify_subscription
from app.whatsapp.types import InboundMessage, StatusUpdate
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


# ---------------------------------------------------------------- accept_webhook (Redis)
def test_new_messages_are_returned_and_a_retried_delivery_is_not():
    payload = p.webhook(messages=[p.text("2 carton surf", wamid="wamid.A"), p.text("aur 1 peti", wamid="wamid.B")])
    assert [m.wamid for m in accept_webhook(payload)] == ["wamid.A", "wamid.B"]
    assert accept_webhook(payload) == []   # Meta delivering the same payload again


def test_status_updates_are_logged_not_returned(caplog):
    failed = p.status("failed", wamid="wamid.OUT2", errors=[{"code": 131047, "title": "Re-engagement message"}])
    with caplog.at_level(logging.INFO, logger="orderwise.whatsapp"):
        assert accept_webhook(p.webhook(statuses=[p.status("read"), failed])) == []
    assert any(r.levelno == logging.INFO and "wamid.OUT1" in r.getMessage() and "read" in r.getMessage()
               for r in caplog.records)
    assert any(r.levelno == logging.WARNING and "131047: Re-engagement message" in r.getMessage()
               for r in caplog.records)
