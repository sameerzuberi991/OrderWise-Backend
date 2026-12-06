"""Distributors chat too: they write in their shops' chats alongside the agent, start a
chat with any shop on OrderWise, and chat with other distributors (read receipts
included), all shown live on the WebSocket."""
import uuid

import pytest
from sqlalchemy import select

from app import models as m
from app.security import create_access_token, hash_pin

RETAILER = "923001111111"   # the seeded demo retailer, Bismillah Kiryana Store in Saddar
HOUSE = "923000000000"      # the seeded distributor


def new_id() -> str:
    return str(uuid.uuid4())


def auth_for(account: m.User) -> dict:
    return {"Authorization": f"Bearer {create_access_token(account.id, account.role)}"}


def login(db, phone) -> m.User:
    return db.scalar(select(m.User).where(m.User.phone == phone))


def shop(db, phone=RETAILER) -> m.Retailer:
    return db.scalar(select(m.Retailer).where(m.Retailer.phone == phone))


@pytest.fixture()
def house(db) -> m.User:
    return login(db, HOUSE)


@pytest.fixture()
def karachi(db) -> m.User:
    """A second distributor."""
    other = m.User(phone="923331234567", name="Karachi Traders", role="distributor", pin_hash=hash_pin("x"))
    db.add(other)
    db.commit()
    return other


def write(client, account, path, text, message_id=None, expect=201):
    res = client.post(path, json={"id": message_id or new_id(), "text": text}, headers=auth_for(account))
    assert res.status_code == expect, res.text
    return res.json()


# ---------------------------------------------------------------- finding who to chat with
def test_a_distributor_finds_shops_by_name_area_or_number_but_only_shops_with_a_login(client, db, house):
    db.add(m.Retailer(name="Saddar Paan Shop", phone="923009999999", area="Saddar"))   # no app login
    db.commit()

    def names(q):
        res = client.get("/messages/retailers", params={"q": q}, headers=auth_for(house))
        assert res.status_code == 200, res.text
        return [s["name"] for s in res.json()]

    assert names("saddar") == ["Bismillah Kiryana Store", "New Quetta Store"]
    assert names("0300 222") == ["Al-Madina General Store"]
    assert len(names("")) == 12
    bismillah = shop(db)
    assert client.get(f"/messages/retailers/{bismillah.id}", headers=auth_for(house)).json() == {
        "retailer_id": bismillah.id, "name": "Bismillah Kiryana Store", "phone": RETAILER, "area": "Saddar"}
    paan = shop(db, "923009999999")
    assert client.get(f"/messages/retailers/{paan.id}", headers=auth_for(house)).status_code == 404
    assert client.get("/messages/retailers", headers=auth_for(login(db, RETAILER))).status_code == 403


def test_a_distributor_finds_other_distributors_but_not_themselves(client, house, karachi):
    found = client.get("/messages/distributors", headers=auth_for(house)).json()
    assert [c["name"] for c in found] == ["Karachi Traders"]


# ---------------------------------------------------------------- writing in a shop's chat
def test_a_distributor_writes_in_a_shops_chat_and_the_shop_sees_it_from_them(client, db, house, karachi, queued):
    bismillah, shop_login = shop(db), login(db, RETAILER)
    message_id = new_id()
    sent = write(client, karachi, f"/messages/inbox/{bismillah.id}", "Kal delivery 11 baje", message_id)
    assert (sent["direction"], sent["author_id"], sent["distributor_id"], sent["retailer_id"]) == (
        "out", karachi.id, karachi.id, bismillah.id)
    assert write(client, karachi, f"/messages/inbox/{bismillah.id}", "Kal delivery 11 baje", message_id)["id"] == \
        sent["id"]                                                             # a retry is stored once

    shop_view = client.get("/messages", params={"distributor_id": karachi.id}, headers=auth_for(shop_login)).json()
    assert [(msg["direction"], msg["text"]) for msg in shop_view] == [("out", "Kal delivery 11 baje")]
    [entry] = client.get("/messages/inbox", headers=auth_for(karachi)).json()
    assert entry["retailer_id"] == bismillah.id and entry["last_message"]["id"] == sent["id"]
    assert client.get("/messages/inbox", headers=auth_for(house)).json() == []   # not the house distributor's chat
    assert queued == []                                                           # no agent works on it


def test_writing_to_a_shop_that_is_not_on_orderwise_is_refused(client, db, house):
    assert write(client, house, "/messages/inbox/999999", "hello", expect=404)["detail"] == \
        "that shop is not on OrderWise"
    assert write(client, house, f"/messages/inbox/{shop(db).id}", "   ", expect=422)["detail"] == "the message is empty"
    res = client.post(f"/messages/inbox/{shop(db).id}", json={"id": new_id(), "text": "hi"},
                      headers=auth_for(login(db, RETAILER)))
    assert res.status_code == 403


def test_the_agents_replies_have_no_author(client, db, retailer_auth, catalogue_db, real_send):
    res = client.post("/messages", json={"id": new_id(), "text": "mera khata batao"}, headers=retailer_auth)
    assert res.status_code == 202
    history = client.get("/messages", headers=retailer_auth).json()
    reply = history[-1]
    assert reply["direction"] == "out" and reply["author_id"] is None


@pytest.fixture()
def catalogue_db(db):
    from app.messaging.service import refresh_aliases
    refresh_aliases(db)
    return db


# ---------------------------------------------------------------- distributor to distributor
def test_two_distributors_chat_and_the_ticks_turn_blue_when_it_is_read(client, house, karachi):
    first = write(client, house, f"/messages/peers/{karachi.id}", "Surf ka stock hai?")
    reply = write(client, karachi, f"/messages/peers/{house.id}", "Haan, 40 carton")
    assert (first["sender_id"], first["recipient_id"], first["read_at"]) == (house.id, karachi.id, None)

    [chat] = client.get("/messages/peers", headers=auth_for(house)).json()
    assert (chat["distributor"]["name"], chat["last_message"]["text"]) == ("Karachi Traders", "Haan, 40 carton")
    [chat] = client.get("/messages/peers", headers=auth_for(karachi)).json()
    assert chat["distributor"]["phone"] == HOUSE

    thread = client.get(f"/messages/peers/{house.id}", headers=auth_for(karachi)).json()
    assert [msg["text"] for msg in thread] == ["Surf ka stock hai?", "Haan, 40 carton"]

    # Karachi opens the chat: house's message is read; Karachi's own reply is not touched
    assert client.post(f"/messages/peers/{house.id}/read", headers=auth_for(karachi)).json() == {
        "read_up_to": first["id"]}
    assert client.post(f"/messages/peers/{house.id}/read", headers=auth_for(karachi)).json() == {"read_up_to": None}
    seen_by_house = client.get(f"/messages/peers/{karachi.id}", headers=auth_for(house)).json()
    assert [msg["read_at"] is not None for msg in seen_by_house] == [True, False]
    assert reply["id"] == seen_by_house[1]["id"]


def test_a_distributor_cannot_message_themselves_or_someone_who_is_not_a_distributor(client, db, house):
    assert write(client, house, f"/messages/peers/{house.id}", "hi", expect=422)["detail"] == \
        "you can't send a message to yourself"
    shop_login = login(db, RETAILER)
    assert write(client, house, f"/messages/peers/{shop_login.id}", "hi", expect=404)["detail"] == \
        "that distributor is not on OrderWise"
    assert client.get("/messages/peers", headers=auth_for(shop_login)).status_code == 403


def test_a_retried_message_to_a_distributor_is_stored_once(client, house, karachi):
    message_id = new_id()
    first = write(client, house, f"/messages/peers/{karachi.id}", "salam", message_id)
    again = write(client, house, f"/messages/peers/{karachi.id}", "salam", message_id)
    assert first["id"] == again["id"]
    assert len(client.get(f"/messages/peers/{karachi.id}", headers=auth_for(house)).json()) == 1


# ---------------------------------------------------------------- live on the socket
def frames_until(ws, done) -> list[dict]:
    frames = []
    while not done(frames):
        frames.append(ws.receive_json())
    return frames


def test_a_distributors_socket_shows_shop_messages_peer_messages_and_read_receipts(client, db, house, karachi,
                                                                                   retailer_auth, queued):
    with client.websocket_connect("/messages/ws") as ws:
        ws.send_json({"type": "auth", "token": create_access_token(karachi.id, "distributor")})
        assert ws.receive_json() == {"type": "ready"}

        # a shop writes to Karachi Traders
        res = client.post("/messages", json={"id": new_id(), "text": "salam karachi", "distributor_id": karachi.id},
                          headers=retailer_auth)
        assert res.status_code == 202
        [frame] = frames_until(ws, lambda fs: len(fs) == 1)
        assert (frame["type"], frame["message"]["text"], frame["message"]["retailer_id"]) == (
            "message", "salam karachi", shop(db).id)

        # another distributor writes to them
        sent = write(client, house, f"/messages/peers/{karachi.id}", "Surf ka stock hai?")
        [frame] = frames_until(ws, lambda fs: len(fs) == 1)
        assert frame == {"type": "direct", "message": sent}

        # Karachi writes back, and house opens the chat: Karachi's ticks turn blue
        mine = write(client, karachi, f"/messages/peers/{house.id}", "Haan")
        client.post(f"/messages/peers/{karachi.id}/read", headers=auth_for(house))
        frames = frames_until(ws, lambda fs: any(f["type"] == "read" for f in fs))
        assert frames[0] == {"type": "direct", "message": mine}
        assert frames[-1] == {"type": "read", "by": house.id, "up_to": mine["id"]}
