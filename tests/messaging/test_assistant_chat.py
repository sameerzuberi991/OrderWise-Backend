"""Each login's own assistant chat (notes, reminders, questions about the notes), and
starring, pinning and forwarding messages in every chat. Groq is off in tests, so the
assistant reads times and answers questions by its rules."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app import models as m
from app.messaging import assistant, repository
from app.messaging.assistant import PAKISTAN, note_kind, rules_reminder
from app.security import create_access_token, hash_pin

RETAILER = "923001111111"   # the seeded demo retailer
HOUSE = "923000000000"      # the seeded distributor
NOON = datetime(2026, 12, 6, 12, 0, tzinfo=PAKISTAN)   # "now" for the time rules: Sat 6 Dec, 12:00 in Pakistan


def new_id() -> str:
    return str(uuid.uuid4())


def auth_for(account: m.User) -> dict:
    return {"Authorization": f"Bearer {create_access_token(account.id, account.role)}"}


def login(db, phone) -> m.User:
    return db.scalar(select(m.User).where(m.User.phone == phone))


def pk(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=PAKISTAN)


def note(client, account, text, expect=201):
    res = client.post("/messages/assistant", json={"id": new_id(), "text": text}, headers=auth_for(account))
    assert res.status_code == expect, res.text
    return res.json()


def assistant_chat(client, account):
    res = client.get("/messages/assistant", headers=auth_for(account))
    assert res.status_code == 200, res.text
    return [(msg["direction"], msg["text"]) for msg in res.json()]


@pytest.fixture()
def shop_login(db) -> m.User:
    return login(db, RETAILER)


@pytest.fixture()
def house(db) -> m.User:
    return login(db, HOUSE)


@pytest.fixture()
def karachi(db) -> m.User:
    other = m.User(phone="923331234567", name="Karachi Traders", role="distributor", pin_hash=hash_pin("x"))
    db.add(other)
    db.commit()
    return other


# ---------------------------------------------------------------- what a note is
@pytest.mark.parametrize("text, kind", [
    ("Al-Noor ka number 0321-1110001", "note"),
    ("Surf ka stock kam hai, Monday ko order", "note"),
    ("kal 10 baje yaad dilana Al-Noor ko call karna", "reminder"),
    ("Remind me at 5pm to collect payment from Surjani", "reminder"),
    ("my reminders", "reminders"),
    ("reminders?", "reminders"),
    ("Al-Noor ka number kya tha?", "question"),
    ("What did I note about Baloch Brothers", "question"),
])
def test_what_a_note_asks_for(text, kind):
    assert note_kind(text) == kind


# ---------------------------------------------------------------- reading the time by rules
@pytest.mark.parametrize("text, at", [
    ("kal 10 baje yaad dilana Al-Noor ko call karna", pk(7, 10)),
    ("shaam 7 baje yaad dilana payment leni hai", pk(6, 19)),
    ("5 baje yaad dilana", pk(6, 17)),                       # a shop's "5 baje" is the afternoon
    ("remind me at 5:30 pm to call Ali", pk(6, 17, 30)),
    ("remind me at 9 to open the shop", pk(7, 9)),            # 9 has passed today: tomorrow at 9
    ("remind me in 10 minutes to call Ali", pk(6, 12, 10)),
    ("2 ghante baad yaad dilana", pk(6, 14)),
    ("parson yaad dilana bank jana hai", pk(8, 10)),          # a day with no time: 10:00
    ("raat ko yaad dilana", pk(6, 21)),
])
def test_reminder_times_are_read_by_the_rules(text, at):
    assert rules_reminder(text, NOON).at == at


def test_a_reminder_with_no_time_has_none():
    reminder = rules_reminder("remind me to call Ali", NOON)
    assert reminder.at is None and reminder.what == "call Ali"


def test_the_models_time_earlier_today_means_tomorrow():
    assert assistant._model_time("2026-12-06 09:00", NOON) == pk(7, 9)
    assert assistant._model_time("2026-12-06 15:00", NOON) == pk(6, 15)
    assert assistant._model_time("2026-11-01 09:00", NOON) is None
    assert assistant._model_time(None, NOON) is None


def test_when_a_reminder_goes_is_said_plainly(monkeypatch):
    from app.contracts import Language
    assert assistant.when_text(pk(6, 17), NOON, Language.en) == "today at 5:00 PM"
    assert assistant.when_text(pk(7, 10), NOON, Language.roman_ur) == "kal 10:00 AM"
    assert assistant.when_text(pk(8, 9, 30), NOON, Language.en) == "on Tue 8 Dec at 9:30 AM"


# ---------------------------------------------------------------- the chat
def test_a_plain_note_is_kept_with_no_reply_and_only_its_writer_sees_it(client, shop_login, house):
    sent = note(client, shop_login, "Al-Noor ka number 0321-1110001")
    assert (sent["direction"], sent["forwarded"]) == ("in", False)
    assert assistant_chat(client, shop_login) == [("in", "Al-Noor ka number 0321-1110001")]
    assert assistant_chat(client, house) == []


def test_a_retried_note_is_kept_once(client, shop_login):
    body = {"id": new_id(), "text": "Monday ko Dalda order"}
    first = client.post("/messages/assistant", json=body, headers=auth_for(shop_login)).json()
    again = client.post("/messages/assistant", json=body, headers=auth_for(shop_login)).json()
    assert first["id"] == again["id"] and len(assistant_chat(client, shop_login)) == 1


def test_a_reminder_is_confirmed_listed_and_sent_once_when_due(client, db, house):
    note(client, house, "kal 10 baje yaad dilana Al-Noor ko call karna")
    [(_, mine), (side, reply)] = assistant_chat(client, house)
    assert side == "out" and reply.startswith("Theek hai, aapko ") and "yaad dila diya jayega" in reply

    note(client, house, "my reminders")
    listed = assistant_chat(client, house)[-1][1]
    assert listed.startswith("Your reminders:\n• ") and "Al-Noor ko call karna" in listed

    due = datetime.now(timezone.utc) + timedelta(days=3)
    assert assistant.send_due_reminders(db, due) == 1
    assert assistant.send_due_reminders(db, due) == 0      # claimed: it goes once
    assert assistant_chat(client, house)[-1] == ("out", "⏰ *Yaad dihani:* kal 10 baje Al-Noor ko call karna")
    note(client, house, "my reminders")
    assert assistant_chat(client, house)[-1][1].startswith("You have no reminders coming up.")


def test_a_reminder_with_no_time_asks_when(client, shop_login):
    note(client, shop_login, "remind me to call Ali")
    assert assistant_chat(client, shop_login)[-1][1].startswith("When should I remind you?")


def test_a_question_is_answered_from_the_notes(client, shop_login):
    note(client, shop_login, "Al-Noor ka number 0321-1110001")
    note(client, shop_login, "Baloch Brothers deliver on Tuesdays")
    note(client, shop_login, "Al-Noor ka number kya tha?")
    assert assistant_chat(client, shop_login)[-1] == ("out", "Aapke notes mein yeh mila:\n• Al-Noor ka number 0321-1110001")
    note(client, shop_login, "When does Hilal deliver?")   # shares "deliver" with a note: that note is shown
    assert assistant_chat(client, shop_login)[-1] == ("out", "From your notes:\n• Baloch Brothers deliver on Tuesdays")
    note(client, shop_login, "Where is the Hilal invoice?")
    assert assistant_chat(client, shop_login)[-1] == ("out", "I couldn't find that in your notes.")


def test_a_models_answer_with_a_number_not_in_the_notes_is_not_sent(client, shop_login, monkeypatch):
    from app.messaging import llm
    note(client, shop_login, "Al-Noor ka number 0321-1110001")
    monkeypatch.setattr(llm, "complete_json", lambda *a: {"reply": "Al-Noor ka number 0300-9999999 hai."})
    note(client, shop_login, "Al-Noor ka number kya tha?")
    assert assistant_chat(client, shop_login)[-1][1] == "Aapke notes mein yeh mila:\n• Al-Noor ka number 0321-1110001"


# ---------------------------------------------------------------- stars and pins
def shop_message(client, shop_login, house, text, queued_ok=True):
    res = client.post("/messages", json={"id": new_id(), "text": text, "distributor_id": house.id},
                      headers=auth_for(shop_login))
    assert res.status_code == 202, res.text
    return res.json()


def mark(client, account, kind, message_id, expect=200, **change):
    res = client.put(f"/messages/marks/{kind}/{message_id}", json=change, headers=auth_for(account))
    assert res.status_code == expect, res.text
    return res.json()


def test_stars_are_per_login_and_show_where_the_message_is(client, db, shop_login, house, karachi, queued):
    sent = shop_message(client, shop_login, house, "2 carton surf chahiye")
    starred = mark(client, shop_login, "shop", sent["id"], starred=True)
    assert starred["chat"] == {"kind": "distributor", "id": house.id}
    assert (starred["chat_name"], starred["mine"], starred["text"]) == (house.name, True, "2 carton surf chahiye")
    assert starred["starred_at"] and starred["pinned_at"] is None

    seen_by_house = mark(client, house, "shop", sent["id"], pinned=True)   # the distributor's own pin
    assert seen_by_house["chat"]["kind"] == "shop" and seen_by_house["mine"] is False
    assert [x["starred_at"] is not None for x in client.get("/messages/marks", headers=auth_for(house)).json()] == [False]

    mark(client, karachi, "shop", sent["id"], expect=404, starred=True)     # not in Karachi Traders' chats
    mark(client, shop_login, "shop", sent["id"], starred=False)
    assert client.get("/messages/marks", headers=auth_for(shop_login)).json() == []


def test_a_chat_keeps_three_pins_and_a_fourth_unpins_the_oldest(client, shop_login):
    notes = [note(client, shop_login, f"note {n}") for n in range(4)]
    for n in notes:
        mark(client, shop_login, "assistant", n["id"], pinned=True)
    pinned = [x["text"] for x in client.get("/messages/marks", headers=auth_for(shop_login)).json() if x["pinned_at"]]
    assert sorted(pinned) == ["note 1", "note 2", "note 3"]


# ---------------------------------------------------------------- forwarding
def forward(client, account, kind, message_id, to, expect=200):
    res = client.post("/messages/forward", json={"id": new_id(), "kind": kind, "message_id": message_id, "to": to},
                      headers=auth_for(account))
    assert res.status_code == expect, res.text
    return res.json()


def test_a_shop_forwards_a_note_into_a_distributors_chat_and_the_assistant_answers_it(
        client, shop_login, house, queued):
    kept = note(client, shop_login, "2 carton surf excel")
    assert forward(client, shop_login, "assistant", kept["id"], [{"kind": "distributor", "id": house.id}]) == {"sent": 1}
    [msg] = client.get("/messages", params={"distributor_id": house.id}, headers=auth_for(shop_login)).json()
    assert (msg["text"], msg["direction"], msg["forwarded"]) == ("2 carton surf excel", "in", True)
    assert [p["text"] for p in queued] == ["2 carton surf excel"]          # queued for the ordering agent


def test_a_distributor_forwards_a_shops_message_to_another_distributor_and_to_their_assistant(
        client, db, shop_login, house, karachi, queued):
    sent = shop_message(client, shop_login, house, "kal 10 baje yaad dilana delivery")
    assert forward(client, house, "shop", sent["id"], [{"kind": "distributor", "id": karachi.id},
                                                       {"kind": "assistant"}]) == {"sent": 2}
    [peer] = client.get(f"/messages/peers/{house.id}", headers=auth_for(karachi)).json()
    assert (peer["text"], peer["forwarded"], peer["sender_id"]) == ("kal 10 baje yaad dilana delivery", True, house.id)
    # Kept in their assistant chat, and not read as a reminder of theirs.
    assert assistant_chat(client, house) == [("in", "kal 10 baje yaad dilana delivery")]
    assert repository.upcoming_reminders(db, house.id) == []


def test_only_a_message_in_your_own_chats_can_be_forwarded_to_at_most_five(client, shop_login, house, karachi):
    kept = note(client, shop_login, "private note")
    forward(client, karachi, "assistant", kept["id"], [{"kind": "assistant"}], expect=404)
    six = [{"kind": "distributor", "id": n} for n in range(1, 7)]
    forward(client, shop_login, "assistant", kept["id"], six, expect=422)
    forward(client, shop_login, "assistant", kept["id"], [{"kind": "shop", "id": 1}], expect=422)   # shops can't
