"""The /webhook routes through FastAPI's test client. Settings are overridden, so these
tests never read .env. Only the end-to-end tests at the bottom use the database."""
import hashlib
import hmac
import json
import statistics
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import app
from app.whatsapp import sender
from app.whatsapp.service import NOT_REGISTERED
from app.whatsapp.session import load_session
from tests.whatsapp import payloads as p

SECRET = "test-app-secret"
VERIFY_TOKEN = "test-verify-token"
BODY = b'{"object":"whatsapp_business_account","entry":[]}'


def sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def use_settings(**values):
    app.dependency_overrides[get_settings] = lambda: Settings(_env_file=None, **values)


@pytest.fixture()
def webhook():
    use_settings(whatsapp_app_secret=SECRET, whatsapp_verify_token=VERIFY_TOKEN)
    try:
        with TestClient(app) as client:  # one event loop for every request in the test
            yield client
    finally:
        app.dependency_overrides.pop(get_settings, None)


# ---------------------------------------------------------------- GET /webhook (handshake)
def test_the_handshake_echoes_the_challenge_as_plain_text(webhook):
    res = webhook.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN,
                                          "hub.challenge": "1158201444"})
    assert res.status_code == 200
    assert res.text == "1158201444"
    assert res.headers["content-type"].startswith("text/plain")


def test_the_handshake_with_a_wrong_or_missing_token_is_forbidden(webhook):
    wrong = {"hub.mode": "subscribe", "hub.verify_token": "a-guess", "hub.challenge": "1"}
    assert webhook.get("/webhook", params=wrong).status_code == 403
    assert webhook.get("/webhook").status_code == 403


# ---------------------------------------------------------------- POST /webhook (messages)
def test_a_signed_message_is_acknowledged_within_100ms(webhook):
    # The median of 20 calls: one slow call can be the machine, a slow route shows in all of them.
    headers = {"X-Hub-Signature-256": sign(BODY), "Content-Type": "application/json"}
    webhook.post("/webhook", content=BODY, headers=headers)  # warm-up
    timings = []
    for _ in range(20):
        started = time.perf_counter()
        res = webhook.post("/webhook", content=BODY, headers=headers)
        timings.append((time.perf_counter() - started) * 1000)
        assert res.status_code == 200
    assert statistics.median(timings) < 100, f"median {statistics.median(timings):.0f} ms"


@pytest.mark.parametrize("header", [None, "sha256=" + "0" * 64, "garbage", sign(BODY, "someone-elses-secret")])
def test_an_unsigned_or_badly_signed_message_is_rejected(webhook, header):
    headers = {"X-Hub-Signature-256": header} if header else {}
    assert webhook.post("/webhook", content=BODY, headers=headers).status_code == 401


def test_the_signature_is_checked_before_the_body_is_parsed(webhook):
    # Not JSON at all: a 401 rather than a 400 or 422 shows nothing parsed it first.
    res = webhook.post("/webhook", content=b"{not json", headers={"X-Hub-Signature-256": "sha256=" + "0" * 64})
    assert res.status_code == 401


def test_every_message_is_rejected_until_the_app_secret_is_set(webhook):
    use_settings(whatsapp_app_secret="")
    assert webhook.post("/webhook", content=BODY, headers={"X-Hub-Signature-256": sign(BODY, "")}).status_code == 401


def post_signed(client, body: bytes):
    return client.post("/webhook", content=body, headers={"X-Hub-Signature-256": sign(body),
                                                          "Content-Type": "application/json"})


def test_a_signed_message_is_marked_seen_and_queued(webhook, fake_redis, queued):
    body = json.dumps(p.webhook(messages=[p.text("Bhai 2 carton surf", wamid="wamid.R1")])).encode()
    assert post_signed(webhook, body).status_code == 200
    assert fake_redis.exists("wa:seen:wamid.R1")
    assert [q["wamid"] for q in queued] == ["wamid.R1"]


def test_a_retried_delivery_still_gets_200_but_is_queued_once(webhook, queued):
    body = json.dumps(p.webhook(messages=[p.text("haan", wamid="wamid.R2")])).encode()
    assert post_signed(webhook, body).status_code == 200
    assert post_signed(webhook, body).status_code == 200
    assert len(queued) == 1


def test_a_signed_body_that_is_not_a_json_object_is_a_bad_request(webhook):
    assert post_signed(webhook, b"{not json").status_code == 400
    assert post_signed(webhook, b"[1, 2]").status_code == 400


# ---------------------------------------------------------------- end to end, CELERY_EAGER=true
# Webhook -> accept_webhook -> process_inbound (run inline) -> handle_inbound, on the seeded database.
def test_end_to_end_an_unknown_number_is_told_it_is_not_registered(webhook, db):
    body = json.dumps(p.webhook(messages=[p.text("salam", wamid="wamid.E1", sender="923009999999")])).encode()
    assert post_signed(webhook, body).status_code == 200
    assert [(m["to"], m["text"]) for m in sender.outbox] == [("923009999999", NOT_REGISTERED)]


def test_end_to_end_a_retailer_message_is_recorded_in_their_session(webhook, db):
    body = json.dumps(p.webhook(messages=[p.text("Bhai 2 carton surf", wamid="wamid.E2")])).encode()
    assert post_signed(webhook, body).status_code == 200
    assert load_session(p.RETAILER).last_inbound_at == datetime.fromtimestamp(int(p.SENT_AT), tz=timezone.utc)
    assert sender.outbox == []
