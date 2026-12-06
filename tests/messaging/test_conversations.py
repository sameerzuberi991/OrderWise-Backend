"""A shop chats with the distributor it picks: finding one, one chat (and one agent
conversation) per distributor, and the distributor's read-only inbox."""
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app import models as m
from app.messaging import repository
from app.messaging.outreach import send_proactive
from app.messaging.service import refresh_aliases
from app.messaging.session import load_session
from app.messaging.types import Stage
from app.security import create_access_token, hash_pin

RETAILER = "923001111111"   # the seeded demo retailer
HOUSE = "923000000000"      # the seeded distributor: the house distributor


def new_id() -> str:
    return str(uuid.uuid4())


def user(db, phone) -> m.User:
    return db.scalar(select(m.User).where(m.User.phone == phone))


@pytest.fixture()
def karachi(db) -> m.User:
    """A second distributor."""
    other = m.User(phone="923331234567", name="Karachi Traders", role="distributor", pin_hash=hash_pin("x"))
    db.add(other)
    db.commit()
    return other


def auth_for(account: m.User) -> dict:
    return {"Authorization": f"Bearer {create_access_token(account.id, account.role)}"}


def post(client, auth, text, distributor_id=None):
    body = {"id": new_id(), "text": text}
    if distributor_id is not None:
        body["distributor_id"] = distributor_id
    res = client.post("/messages", json=body, headers=auth)
    assert res.status_code == 202, res.text
    return res.json()


# ---------------------------------------------------------------- finding a distributor
def test_a_shop_finds_distributors_by_name_or_number(client, retailer_auth, karachi):
    def names(q):
        res = client.get("/messages/distributors", params={"q": q}, headers=retailer_auth)
        assert res.status_code == 200, res.text
        return [c["name"] for c in res.json()]

    assert names("") == ["Karachi Traders", "OrderWise Distributor"]   # all of them, by name
    assert names("karachi") == ["Karachi Traders"]
    assert names("0333 123") == ["Karachi Traders"]                     # a local number finds 92333...
    assert names("923000") == ["OrderWise Distributor"]
    assert names("nobody like this") == []


def test_only_distributors_are_found(client, retailer_auth, db):
    shop_login = user(db, RETAILER)
    assert client.get(f"/messages/distributors/{shop_login.id}", headers=retailer_auth).status_code == 404
    house = user(db, HOUSE)
    assert client.get(f"/messages/distributors/{house.id}", headers=retailer_auth).json() == {
        "id": house.id, "name": "OrderWise Distributor", "phone": HOUSE}


# ---------------------------------------------------------------- one chat per distributor
def test_each_distributor_has_its_own_chat_and_the_latest_is_listed_first(client, retailer_auth, queued, db, karachi):
    house = user(db, HOUSE)
    to_house = post(client, retailer_auth, "salam")                       # no distributor named: the house one
    to_karachi = post(client, retailer_auth, "2 carton surf", karachi.id)
    assert (to_house["distributor_id"], to_karachi["distributor_id"]) == (house.id, karachi.id)

    def texts(distributor_id=None):
        params = {"distributor_id": distributor_id} if distributor_id else {}
        return [msg["text"] for msg in client.get("/messages", params=params, headers=retailer_auth).json()]

    assert texts(karachi.id) == ["2 carton surf"]
    assert texts(house.id) == texts() == ["salam"]

    chats = client.get("/messages/conversations", headers=retailer_auth).json()
    assert [(c["distributor"]["name"], c["last_message"]["text"]) for c in chats] == [
        ("Karachi Traders", "2 carton surf"), ("OrderWise Distributor", "salam")]
    assert [p["distributor_id"] for p in queued] == [house.id, karachi.id]


def test_old_messages_that_name_no_distributor_are_the_house_distributors(client, retailer_auth, db):
    shop_login = user(db, RETAILER)
    repository.save_message(db, shop_login.id, shop_login.retailer_id, "in", "from before")
    [chat] = client.get("/messages/conversations", headers=retailer_auth).json()
    assert chat["distributor"]["phone"] == HOUSE and chat["last_message"]["text"] == "from before"
    assert [msg["text"] for msg in client.get("/messages", headers=retailer_auth).json()] == ["from before"]


def test_a_message_to_someone_who_is_not_a_distributor_is_refused(client, retailer_auth, queued, db):
    shop_login = user(db, RETAILER)
    for bad in (shop_login.id, 999999):
        res = client.post("/messages", json={"id": new_id(), "text": "hi", "distributor_id": bad},
                          headers=retailer_auth)
        assert res.status_code == 422 and "not on OrderWise" in res.json()["detail"]
    assert queued == []


# ---------------------------------------------------------------- the agent answers in each chat separately
@pytest.fixture()
def catalogue(db):
    refresh_aliases(db)
    return db


def replies(client, auth, sent, distributor_id):
    history = client.get("/messages", params={"distributor_id": distributor_id}, headers=auth).json()
    return [msg for msg in history if msg["id"] > sent["id"] and msg["direction"] == "out"]


def test_the_agent_replies_in_the_chat_the_message_came_from(client, retailer_auth, catalogue, karachi, real_send):
    shop_login = user(catalogue, RETAILER)
    house = user(catalogue, HOUSE)
    before = catalogue.scalar(select(func.max(m.Order.id)))

    sent = post(client, retailer_auth, "2 carton surf chahiye", karachi.id)
    [quote] = replies(client, retailer_auth, sent, karachi.id)
    assert quote["text"].startswith("Aap ka order:") and quote["distributor_id"] == karachi.id
    assert load_session(shop_login.id, karachi.id).stage is Stage.awaiting_confirm
    assert load_session(shop_login.id).stage is Stage.idle     # the house chat is untouched

    # "haan" in the other chat does not confirm Karachi Traders' quote
    post(client, retailer_auth, "haan", house.id)
    catalogue.expire_all()
    assert catalogue.scalar(select(func.max(m.Order.id))) == before

    sent = post(client, retailer_auth, "haan", karachi.id)
    [receipt] = replies(client, retailer_auth, sent, karachi.id)
    catalogue.expire_all()
    order = catalogue.scalar(select(m.Order).order_by(m.Order.id.desc()).limit(1))
    assert order.id != before and receipt["text"].startswith(f"✅ Order #{order.id}")
    assert [(i.quantity, i.unit_price) for i in order.items] == [(24, Decimal(780))]


def test_the_socket_carries_each_chats_distributor(client, catalogue, karachi, real_send):
    shop_login = user(catalogue, RETAILER)
    with client.websocket_connect("/messages/ws") as ws:
        ws.send_json({"type": "auth", "token": create_access_token(shop_login.id, "retailer")})
        assert ws.receive_json() == {"type": "ready"}
        ws.send_json({"type": "send", "id": new_id(), "text": "mera khata batao", "distributor_id": karachi.id})
        frames = []
        while not any(f["type"] == "message" and f["message"]["direction"] == "out" for f in frames):
            frames.append(ws.receive_json())
    shown = [f["message"] for f in frames if f["type"] in ("ack", "message")]
    assert {msg["distributor_id"] for msg in shown} == {karachi.id}


def test_a_reminder_goes_into_the_chat_the_shop_used_last(client, retailer_auth, catalogue, karachi, real_send):
    shop = catalogue.scalar(select(m.Retailer).where(m.Retailer.phone == RETAILER))
    post(client, retailer_auth, "salam", karachi.id)
    assert send_proactive(catalogue, shop, "Surf Excel par 10% off!").ok
    history = client.get("/messages", params={"distributor_id": karachi.id}, headers=retailer_auth).json()
    assert history[-1]["text"] == "Surf Excel par 10% off!"


# ---------------------------------------------------------------- the distributor reads their chats
def test_a_distributor_reads_only_their_own_chats(client, retailer_auth, distributor_auth, queued, db, karachi):
    shop = db.scalar(select(m.Retailer).where(m.Retailer.phone == RETAILER))
    post(client, retailer_auth, "salam house")
    post(client, retailer_auth, "salam karachi", karachi.id)

    [entry] = client.get("/messages/inbox", headers=auth_for(karachi)).json()
    assert (entry["retailer_id"], entry["name"], entry["last_message"]["text"]) == (
        shop.id, shop.name, "salam karachi")
    thread = client.get(f"/messages/inbox/{shop.id}", headers=auth_for(karachi)).json()
    assert [msg["text"] for msg in thread] == ["salam karachi"]

    house_thread = client.get(f"/messages/inbox/{shop.id}", headers=distributor_auth).json()
    assert [msg["text"] for msg in house_thread] == ["salam house"]
    assert client.get("/messages/inbox", headers=retailer_auth).status_code == 403
