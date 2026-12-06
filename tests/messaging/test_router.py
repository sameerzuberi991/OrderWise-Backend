"""The in-app chat routes through FastAPI's test client, on the seeded test database:
GET/POST /messages, the /messages/ws WebSocket, and /dev/simulate."""
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect

from app.identity import khata_balance, retailer_for_phone
from app.main import app
from app.messaging.service import NOT_REGISTERED, refresh_aliases
from app.messaging.session import load_session
from app.messaging.types import Stage
from app.models import Message, Order, Product, User
from app.security import create_access_token
from app.services.orders import load_orders

RETAILER = "923001111111"   # the seeded demo retailer (tests/conftest.py RETAILER_PHONE)


def new_id() -> str:
    return str(uuid.uuid4())


def shop_login(db) -> User:
    return db.scalar(select(User).where(User.phone == RETAILER))


# ---------------------------------------------------------------- GET / POST /messages
def test_the_chat_needs_a_retailer_login(client, distributor_auth):
    assert client.get("/messages").status_code == 401
    assert client.post("/messages", json={"id": new_id(), "text": "hi"}).status_code == 401
    assert client.get("/messages", headers=distributor_auth).status_code == 403


def test_a_posted_message_is_stored_and_queued_and_a_retry_is_not(client, retailer_auth, queued):
    body = {"id": new_id(), "text": "Bhai 2 carton surf"}
    first = client.post("/messages", json=body, headers=retailer_auth)
    assert first.status_code == 202, first.text
    assert (first.json()["direction"], first.json()["text"], first.json()["client_id"]) == (
        "in", "Bhai 2 carton surf", body["id"])
    again = client.post("/messages", json=body, headers=retailer_auth)
    assert again.json()["id"] == first.json()["id"] and len(queued) == 1


def test_a_message_that_cannot_be_taken_is_422_with_the_reason(client, retailer_auth, queued):
    res = client.post("/messages", json={"id": new_id(), "text": "   "}, headers=retailer_auth)
    assert res.status_code == 422 and "empty" in res.json()["detail"]
    assert queued == []


def test_history_is_oldest_first_and_pages_back(client, retailer_auth, queued):
    for n in range(3):
        client.post("/messages", json={"id": new_id(), "text": f"message {n}"}, headers=retailer_auth)
    history = client.get("/messages", headers=retailer_auth).json()
    assert [m["text"] for m in history] == ["message 0", "message 1", "message 2"]
    older = client.get("/messages", params={"before": history[-1]["id"], "limit": 1}, headers=retailer_auth).json()
    assert [m["text"] for m in older] == ["message 1"]


def test_each_retailer_sees_only_their_own_chat(client, retailer_auth, queued, db):
    client.post("/messages", json={"id": new_id(), "text": "mine"}, headers=retailer_auth)
    other = db.scalar(select(User).where(User.phone == "923002222222"))
    theirs = {"Authorization": f"Bearer {create_access_token(other.id, 'retailer')}"}
    assert client.get("/messages", headers=theirs).json() == []


# ---------------------------------------------------------------- end to end, CELERY_EAGER=true
# POST /messages -> accept_message -> process_inbound (inline) -> handle_inbound -> send_message (stored).
@pytest.fixture()
def catalogue(db):
    """The seeded products with every alias embedded (the stand-in model from conftest.py)."""
    refresh_aliases(db)
    return db


def say(client, auth, text: str) -> list[str]:
    """Send a message; return the agent's replies to it, from the chat history."""
    sent = client.post("/messages", json={"id": new_id(), "text": text}, headers=auth)
    assert sent.status_code == 202, sent.text
    history = client.get("/messages", headers=auth).json()
    return [m["text"] for m in history if m["id"] > sent.json()["id"] and m["direction"] == "out"]


def new_orders(db, since: int) -> list[Order]:
    db.expire_all()
    return list(db.scalars(select(Order).where(Order.id > since)))


def test_end_to_end_a_clear_order_is_quoted_and_haan_places_it(client, retailer_auth, catalogue, real_send):
    before = catalogue.scalar(select(func.max(Order.id)))
    assert say(client, retailer_auth, "Bhai 2 carton surf chahiye") == [   # "surf" is an alias; 12 per carton
        "Aap ka order:\n1. Surf Excel 1kg: 24 piece × Rs 780 = Rs 18,720\nTotal: *Rs 18,720*\n\n"
        "Confirm karne ke liye *haan* likhein, cancel ke liye *nahi*."]
    user = shop_login(catalogue)
    assert load_session(user.id).stage is Stage.awaiting_confirm

    [receipt] = say(client, retailer_auth, "haan")
    [order] = new_orders(catalogue, before)
    assert order.status == "pending"
    assert [(i.product.name, i.quantity, i.unit_price) for i in order.items] == [("Surf Excel 1kg", 24, Decimal(780))]
    assert receipt == f"✅ Order #{order.id} confirm ho gaya. Total: *Rs 18,720*."
    assert load_session(user.id).stage is Stage.idle


def test_end_to_end_nahi_places_nothing(client, retailer_auth, catalogue, real_send):
    before = catalogue.scalar(select(func.max(Order.id)))
    say(client, retailer_auth, "2 carton surf chahiye")
    assert say(client, retailer_auth, "nahi") == ["Theek hai, order cancel kar diya."]
    assert new_orders(catalogue, before) == []


def test_end_to_end_a_khata_question_gets_the_balance(client, retailer_auth, catalogue, real_send):
    retailer = retailer_for_phone(catalogue, RETAILER)
    owed = khata_balance(catalogue, retailer.id)
    assert say(client, retailer_auth, "mera khata batao") == [   # Groq is off in tests: the fixed reply
        f"{retailer.name}, aap ka khata baqaya *Rs {owed:,.0f}* hai."]


def test_end_to_end_wohi_pichla_order_quotes_the_last_order(client, retailer_auth, catalogue, real_send):
    retailer = retailer_for_phone(catalogue, RETAILER)
    [last] = load_orders(catalogue, retailer_id=retailer.id, limit=1)
    say(client, retailer_auth, "wohi pichla order bhej do")
    quote = load_session(shop_login(catalogue).id).pending_decision
    assert [(i.product_id, int(i.qty)) for i in quote.items] == [(i.product_id, i.quantity) for i in last.items
                                                                   if i.product.active]


def test_end_to_end_a_carton_of_unknown_size_is_asked_about_and_the_answer_settles_it(
        client, retailer_auth, catalogue, real_send):
    syrup = catalogue.scalar(select(Product).where(Product.sku == "GT-SYR-800"))
    syrup.expiry_date = None   # seeded as expired; here it only stands for a product with no pack size
    catalogue.commit()
    assert say(client, retailer_auth, "2 carton rose syrup 800ml chahiye") == [   # Rose Syrup has no pack size
        "Rose Syrup 800ml ke ek carton mein kitne piece hain? Sirf number likh dein."]
    [quote] = say(client, retailer_auth, "12")
    assert "Rose Syrup 800ml: 24 piece" in quote
    assert load_session(shop_login(catalogue).id).stage is Stage.awaiting_confirm


def test_end_to_end_haan_places_the_order_at_the_quoted_offer_price(client, retailer_auth, catalogue, real_send):
    """G7: the order keeps the price the quote showed, offers included."""
    before = catalogue.scalar(select(func.max(Order.id)))
    [quote] = say(client, retailer_auth, "7 ketchup chahiye")   # seeded: 5% off at 6 or more
    assert "Total: *Rs 3,657.50*" in quote
    [receipt] = say(client, retailer_auth, "haan")
    assert "Rs 3,657.50" in receipt and "tabdeeli" not in receipt   # no "differs from the quote" note
    [order] = new_orders(catalogue, before)
    assert [(i.quantity, i.unit_price) for i in order.items] == [(7, Decimal("522.50"))]


def test_end_to_end_a_product_we_dont_sell_is_answered_not_in_stock(client, retailer_auth, catalogue, real_send):
    assert say(client, retailer_auth, "2 carton cement chahiye") == [
        'Maaf kijiye, "cement" hamare paas stock mein nahi hai.']
    assert load_session(shop_login(catalogue).id).stage is Stage.idle


def test_end_to_end_an_expired_product_is_never_quoted(client, retailer_auth, catalogue, real_send):
    before = catalogue.scalar(select(func.max(Order.id)))
    say(client, retailer_auth, "2 carton rose syrup 800ml chahiye")   # seeded as expired; asks the carton size
    [reply] = say(client, retailer_auth, "12")
    assert reply == ("Maaf kijiye, in mein se koi item abhi order nahi ho sakta. "
                     "Rose Syrup 800ml ka stock expire ho gaya hai, isliye order mein nahi dala.")
    assert load_session(shop_login(catalogue).id).stage is not Stage.awaiting_confirm
    assert say(client, retailer_auth, "haan") and new_orders(catalogue, before) == []


def test_end_to_end_a_login_with_no_shop_is_told_so(client, catalogue, real_send):
    loose = User(phone="923009990000", name="Not a shop", role="retailer", retailer_id=None, pin_hash="x")
    # a retailer login must name a retailer in Postgres; the test database allows it, the app never creates one
    catalogue.add(loose)
    catalogue.commit()
    auth = {"Authorization": f"Bearer {create_access_token(loose.id, 'retailer')}"}
    assert say(client, auth, "salam") == [NOT_REGISTERED]


# ---------------------------------------------------------------- WS /messages/ws
def frames_until(ws, done) -> list[dict]:
    """Read frames until done(frames) is true."""
    frames = []
    while not done(frames):
        frames.append(ws.receive_json())
    return frames


def test_the_socket_needs_a_valid_token_in_its_first_frame(client, db):
    for first in ({"type": "auth", "token": "not-a-token"}, {"type": "send", "id": new_id(), "text": "hi"}):
        with client.websocket_connect("/messages/ws") as ws:
            ws.send_json(first)
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_json()
            assert closed.value.code == 4401


def test_a_distributor_listens_on_the_socket_but_sends_over_post(client, db):
    distributor = db.scalar(select(User).where(User.role == "distributor"))
    with client.websocket_connect("/messages/ws") as ws:
        ws.send_json({"type": "auth", "token": create_access_token(distributor.id, "distributor")})
        assert ws.receive_json() == {"type": "ready"}
        ws.send_json({"type": "send", "id": "m-12345678", "text": "hi"})
        error = ws.receive_json()
        assert (error["type"], error["id"]) == ("error", "m-12345678") and "POST" in error["error"]
    assert db.scalar(select(func.count()).select_from(Message)) == 0


def test_a_message_sent_on_the_socket_is_acked_and_the_reply_arrives_live(client, catalogue, real_send):
    user = shop_login(catalogue)
    message_id = new_id()
    with client.websocket_connect("/messages/ws") as ws:
        ws.send_json({"type": "auth", "token": create_access_token(user.id, "retailer")})
        assert ws.receive_json() == {"type": "ready"}
        ws.send_json({"type": "send", "id": message_id, "text": "mera khata batao"})
        frames = frames_until(ws, lambda fs: any(f["type"] == "ack" for f in fs)
                              and any(f["type"] == "message" and f["message"]["direction"] == "out" for f in fs))
        ws.send_json({"type": "ping"})
        assert frames_until(ws, lambda fs: fs and fs[-1]["type"] == "pong")[-1] == {"type": "pong"}
    [ack] = [f for f in frames if f["type"] == "ack"]
    assert ack["id"] == message_id and ack["message"]["text"] == "mera khata batao"
    shown = [(f["message"]["direction"], f["message"]["text"]) for f in frames if f["type"] == "message"]
    assert shown[0] == ("in", "mera khata batao")                      # the echo, for the shop's other tabs
    assert shown[1][0] == "out" and "khata baqaya" in shown[1][1]      # the agent's reply, pushed live


def test_a_bad_frame_gets_an_error_and_the_socket_stays_open(client, catalogue):
    user = shop_login(catalogue)
    with client.websocket_connect("/messages/ws") as ws:
        ws.send_json({"type": "auth", "token": create_access_token(user.id, "retailer")})
        assert ws.receive_json() == {"type": "ready"}
        ws.send_text("{not json")
        assert ws.receive_json()["type"] == "error"
        ws.send_json({"type": "send", "id": "x", "text": "hi"})
        error = ws.receive_json()
        assert (error["type"], error["id"]) == ("error", "x") and "id must be" in error["error"]
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


def test_a_send_that_fails_on_the_server_gets_an_error_and_the_socket_stays_open(client, catalogue, monkeypatch):
    def unreachable(*args, **kwargs):
        raise ConnectionError("Redis is down")
    monkeypatch.setattr("app.routers.messages.accept_message", unreachable)
    user = shop_login(catalogue)
    with client.websocket_connect("/messages/ws") as ws:
        ws.send_json({"type": "auth", "token": create_access_token(user.id, "retailer")})
        assert ws.receive_json() == {"type": "ready"}
        ws.send_json({"type": "send", "id": "m-1", "text": "hi"})
        error = ws.receive_json()
        assert (error["type"], error["id"]) == ("error", "m-1") and "Redis" not in error["error"]
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


# ---------------------------------------------------------------- POST /dev/simulate (the demo backup)
def test_simulate_shows_the_replies_and_writes_nothing_into_the_chat(client, distributor_auth, catalogue):
    res = client.post("/dev/simulate", json={"phone": RETAILER, "text": "2 carton surf chahiye"},
                      headers=distributor_auth)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["replies"][0].startswith("Aap ka order:\n1. Surf Excel 1kg: 24 piece × Rs 780")
    assert body["debug"]["language"] == "roman_ur" and body["debug"]["stage"] == "awaiting_confirm"
    assert body["debug"]["decision"]["price"] == 18720
    assert body["debug"]["matches"]["surf"][0]["name"] == "Surf Excel 1kg"
    assert catalogue.scalar(select(func.count()).select_from(Message)) == 0

    before = catalogue.scalar(select(func.max(Order.id)))
    res = client.post("/dev/simulate", json={"phone": RETAILER, "text": "haan"}, headers=distributor_auth)
    [order] = new_orders(catalogue, before)
    assert res.json()["replies"] == [f"✅ Order #{order.id} confirm ho gaya. Total: *Rs 18,720*."]


def test_simulate_is_for_the_distributor_only(client, retailer_auth):
    res = client.post("/dev/simulate", json={"phone": RETAILER, "text": "salam"}, headers=retailer_auth)
    assert res.status_code == 403


def test_simulate_needs_a_phone_and_a_message(client, distributor_auth):
    res = client.post("/dev/simulate", json={"phone": RETAILER, "text": ""}, headers=distributor_auth)
    assert res.status_code == 422
