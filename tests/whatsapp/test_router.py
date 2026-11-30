"""The /webhook routes through FastAPI's test client. Settings are overridden, so these
tests never read .env. Only the end-to-end tests at the bottom use the database."""
import hashlib
import hmac
import json
import statistics
import time
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import Settings, get_settings
from app.identity import khata_balance, retailer_for_phone
from app.main import app
from app.models import Order
from app.services.orders import load_orders
from app.whatsapp import sender
from app.whatsapp.service import NOT_REGISTERED, refresh_aliases
from app.whatsapp.session import load_session
from app.whatsapp.types import Stage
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


@pytest.fixture()
def catalogue(db):
    """The seeded products with every alias embedded (the stand-in model from conftest.py)."""
    refresh_aliases(db)
    return db


def say(client, text: str, wamid: str):
    body = json.dumps(p.webhook(messages=[p.text(text, wamid=wamid)])).encode()
    assert post_signed(client, body).status_code == 200


def new_orders(db, since: int) -> list[Order]:
    db.expire_all()
    return list(db.scalars(select(Order).where(Order.id > since)))


def test_end_to_end_a_clear_order_is_quoted_and_haan_places_it(webhook, catalogue):
    before = catalogue.scalar(select(func.max(Order.id)))
    say(webhook, "Bhai 2 carton surf chahiye", "wamid.E2")   # "surf" is an alias; 12 per carton, Rs 780 each
    state = load_session(p.RETAILER)
    assert state.last_inbound_at == datetime.fromtimestamp(int(p.SENT_AT), tz=timezone.utc)
    assert (state.stage, state.pending_ask) == (Stage.awaiting_confirm, None)
    assert sender.outbox[-1]["text"] == (
        "Aap ka order:\n1. Surf Excel 1kg: 24 piece × Rs 780 = Rs 18,720\nTotal: *Rs 18,720*\n\n"
        "Confirm karne ke liye *haan* likhein, cancel ke liye *nahi*.")

    say(webhook, "haan", "wamid.E2b")
    [order] = new_orders(catalogue, before)
    assert (order.source, order.status) == ("whatsapp", "pending")
    assert [(i.product.name, i.quantity, i.unit_price) for i in order.items] == [("Surf Excel 1kg", 24, Decimal(780))]
    assert order.trace_id is None   # the stand-in engine saves no trace to link
    assert sender.outbox[-1]["text"] == f"✅ Order #{order.id} confirm ho gaya. Total: *Rs 18,720*."
    assert load_session(p.RETAILER).stage is Stage.idle


def test_end_to_end_nahi_places_nothing(webhook, catalogue):
    before = catalogue.scalar(select(func.max(Order.id)))
    say(webhook, "2 carton surf chahiye", "wamid.E5")
    say(webhook, "nahi", "wamid.E6")
    assert new_orders(catalogue, before) == []
    assert sender.outbox[-1]["text"] == "Theek hai, order cancel kar diya."


def test_end_to_end_a_khata_question_gets_the_balance(webhook, catalogue):
    retailer = retailer_for_phone(catalogue, p.RETAILER)
    owed = khata_balance(catalogue, retailer.id)
    say(webhook, "mera khata batao", "wamid.E7")   # Groq is off in tests: the fixed reply
    assert sender.outbox[-1]["text"] == f"{retailer.name}, aap ka khata baqaya *Rs {owed:,.0f}* hai."


def test_end_to_end_wohi_pichla_order_quotes_the_last_order(webhook, catalogue):
    retailer = retailer_for_phone(catalogue, p.RETAILER)
    [last] = load_orders(catalogue, retailer_id=retailer.id, limit=1)
    say(webhook, "wohi pichla order bhej do", "wamid.E8")
    quote = load_session(p.RETAILER).pending_decision
    assert [(i.product_id, int(i.qty)) for i in quote.items] == [(i.product_id, i.quantity) for i in last.items
                                                                   if i.product.active]


def test_end_to_end_a_carton_of_unknown_size_is_asked_about_and_the_answer_settles_it(webhook, catalogue):
    say(webhook, "2 carton rose syrup 800ml chahiye", "wamid.E3")   # Rose Syrup has no pack size
    [question] = sender.outbox
    assert question["text"] == "Rose Syrup 800ml ke ek carton mein kitne piece hain? Sirf number likh dein."
    state = load_session(p.RETAILER)
    assert state.stage is Stage.awaiting_clarify and state.pending_ask.kind == "pack_size"

    say(webhook, "12", "wamid.E4")
    state = load_session(p.RETAILER)
    assert (state.stage, state.pending_intent, state.pending_ask) == (Stage.awaiting_confirm, None, None)
    assert len(sender.outbox) == 2   # settled: the quote follows the question
    assert "Rose Syrup 800ml: 24 piece" in sender.outbox[-1]["text"]


# ---------------------------------------------------------------- POST /dev/simulate (the demo backup)
def test_simulate_shows_the_replies_and_what_was_understood(client, distributor_auth, catalogue):
    res = client.post("/dev/simulate", json={"phone": p.RETAILER, "text": "2 carton surf chahiye"},
                      headers=distributor_auth)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["replies"][0].startswith("Aap ka order:\n1. Surf Excel 1kg: 24 piece × Rs 780")
    assert body["debug"]["language"] == "roman_ur" and body["debug"]["stage"] == "awaiting_confirm"
    assert body["debug"]["decision"]["price"] == 18720
    assert body["debug"]["matches"]["surf"][0]["name"] == "Surf Excel 1kg"
    assert sender.outbox == []   # nothing went to WhatsApp

    before = catalogue.scalar(select(func.max(Order.id)))
    res = client.post("/dev/simulate", json={"phone": p.RETAILER, "text": "haan"}, headers=distributor_auth)
    [order] = new_orders(catalogue, before)
    assert res.json()["replies"] == [f"✅ Order #{order.id} confirm ho gaya. Total: *Rs 18,720*."]


def test_simulate_is_for_the_distributor_only(client, retailer_auth):
    res = client.post("/dev/simulate", json={"phone": p.RETAILER, "text": "salam"}, headers=retailer_auth)
    assert res.status_code == 403


def test_simulate_needs_a_phone_and_a_message(client, distributor_auth):
    res = client.post("/dev/simulate", json={"phone": p.RETAILER, "text": ""}, headers=distributor_auth)
    assert res.status_code == 422
