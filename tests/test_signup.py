"""Sign-up with an emailed code: POST /auth/signup, /auth/signup/verify, /auth/signup/resend."""
import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app import mailer
from app.config import get_settings
from app.models import PendingSignup, Retailer, User
from tests.conftest import RETAILER_PHONE

PASSWORD = "chai-aur-biscuit"
DISTRIBUTOR_CODE = "orderwise-distributor-code"


@pytest.fixture()
def outbox(monkeypatch):
    """Every email the API sends, instead of sending it."""
    sent: list[dict] = []
    monkeypatch.setattr(mailer, "send_email", lambda to, subject, body: sent.append(
        {"to": to, "subject": subject, "body": body}))
    return sent


@pytest.fixture()
def distributor_code(monkeypatch):
    monkeypatch.setattr(get_settings(), "distributor_signup_code", DISTRIBUTOR_CODE)
    return DISTRIBUTOR_CODE


def details(**overrides) -> dict:
    base = {"role": "retailer", "name": "Al-Madina General Store", "email": "Madina.Store@Example.com",
            "phone": "0321-7654321", "password": PASSWORD}
    return {**base, **overrides}


def code_in(email: dict) -> str:
    return re.search(r"\b(\d{6})\b", email["body"]).group(1)


def start(client, **overrides) -> dict:
    res = client.post("/auth/signup", json=details(**overrides))
    assert res.status_code == 202, res.text
    return res.json()


def test_retailer_signs_up_confirms_the_code_and_can_log_in(client, db, outbox):
    started = start(client)
    assert started["email"] == "madina.store@example.com"
    assert len(outbox) == 1 and outbox[0]["to"] == "madina.store@example.com"
    assert code_in(outbox[0]) in outbox[0]["subject"]
    # nothing is created before the code is confirmed
    assert db.scalar(select(User).where(User.phone == "923217654321")) is None

    res = client.post("/auth/signup/verify", json={"signup_id": started["signup_id"], "code": code_in(outbox[0])})
    assert res.status_code == 200, res.text
    user = res.json()["user"]
    assert user["role"] == "retailer" and user["phone"] == "923217654321"
    assert user["email"] == "madina.store@example.com" and user["name"] == "Al-Madina General Store"

    shop = db.get(Retailer, user["retailer_id"])
    assert shop.name == "Al-Madina General Store" and shop.phone == "923217654321" and shop.area == ""
    headers = {"Authorization": f"Bearer {res.json()['access_token']}"}
    assert client.get("/retailers/me", headers=headers).json()["phone"] == "923217654321"
    assert db.scalar(select(PendingSignup)) is None

    login = client.post("/auth/login", json={"phone": "0321 7654321", "pin": PASSWORD})
    assert login.status_code == 200 and login.json()["user"]["id"] == user["id"]
    assert client.post("/auth/login", json={"phone": "0321 7654321", "pin": "wrong-password"}).status_code == 401


def test_a_code_works_once(client, outbox):
    started = start(client)
    body = {"signup_id": started["signup_id"], "code": code_in(outbox[0])}
    assert client.post("/auth/signup/verify", json=body).status_code == 200
    assert client.post("/auth/signup/verify", json=body).status_code == 404


def test_distributor_sign_up_is_closed_without_a_code_in_settings(client, outbox):
    res = client.post("/auth/signup", json=details(role="distributor", signup_code="anything"))
    assert res.status_code == 403 and "closed" in res.json()["detail"]
    assert outbox == []


def test_distributor_needs_the_right_code(client, outbox, distributor_code):
    wrong = client.post("/auth/signup", json=details(role="distributor", signup_code="guess"))
    missing = client.post("/auth/signup", json=details(role="distributor"))
    assert wrong.status_code == missing.status_code == 403
    assert outbox == []

    started = start(client, role="distributor", name="Karachi Traders", signup_code=f" {distributor_code} ")
    res = client.post("/auth/signup/verify", json={"signup_id": started["signup_id"], "code": code_in(outbox[0])})
    assert res.status_code == 200
    user = res.json()["user"]
    assert user["role"] == "distributor" and user["retailer_id"] is None
    headers = {"Authorization": f"Bearer {res.json()['access_token']}"}
    assert client.get("/retailers", headers=headers).status_code == 200


def test_taken_phone_or_email_is_refused(client, outbox):
    taken_phone = client.post("/auth/signup", json=details(phone=RETAILER_PHONE))
    assert taken_phone.status_code == 409 and "mobile number" in taken_phone.json()["detail"]

    started = start(client)
    client.post("/auth/signup/verify", json={"signup_id": started["signup_id"], "code": code_in(outbox[0])})
    taken_email = client.post("/auth/signup", json=details(phone="03001239999", email="MADINA.store@example.com"))
    assert taken_email.status_code == 409 and "email" in taken_email.json()["detail"]


def test_details_are_checked(client, outbox):
    for overrides, word in [({"email": "not-an-email"}, "email"), ({"phone": "12345"}, "mobile"),
                            ({"password": "short"}, "password"), ({"name": "   "}, "name")]:
        res = client.post("/auth/signup", json=details(**overrides))
        assert res.status_code == 422, overrides
        assert word in res.json()["detail"].lower()
    assert outbox == []


def test_wrong_codes_run_out(client, outbox):
    started = start(client)
    right = code_in(outbox[0])
    wrong = "000000" if right != "000000" else "111111"
    for left in (4, 3, 2, 1):
        res = client.post("/auth/signup/verify", json={"signup_id": started["signup_id"], "code": wrong})
        assert res.status_code == 400 and f"{left} tr" in res.json()["detail"]
    client.post("/auth/signup/verify", json={"signup_id": started["signup_id"], "code": wrong})
    locked = client.post("/auth/signup/verify", json={"signup_id": started["signup_id"], "code": right})
    assert locked.status_code == 429


def test_expired_code_is_refused(client, db, outbox):
    started = start(client)
    pending = db.scalar(select(PendingSignup))
    pending.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()
    res = client.post("/auth/signup/verify", json={"signup_id": started["signup_id"], "code": code_in(outbox[0])})
    assert res.status_code == 400 and "expired" in res.json()["detail"]


def test_resend_waits_then_replaces_the_code(client, db, outbox):
    started = start(client)
    too_soon = client.post("/auth/signup/resend", json={"signup_id": started["signup_id"]})
    assert too_soon.status_code == 429 and "seconds" in too_soon.json()["detail"]

    pending = db.scalar(select(PendingSignup))
    pending.sent_at = datetime.now(timezone.utc) - timedelta(minutes=2)
    db.commit()
    assert client.post("/auth/signup/resend", json={"signup_id": started["signup_id"]}).status_code == 200
    assert len(outbox) == 2
    old, new = code_in(outbox[0]), code_in(outbox[1])
    if old != new:
        stale = client.post("/auth/signup/verify", json={"signup_id": started["signup_id"], "code": old})
        assert stale.status_code == 400
    ok = client.post("/auth/signup/verify", json={"signup_id": started["signup_id"], "code": new})
    assert ok.status_code == 200


def test_signing_up_again_replaces_the_pending_one(client, db, outbox):
    first = start(client)
    second = start(client, name="Madina Store (new)")
    assert first["signup_id"] != second["signup_id"]
    assert len(db.scalars(select(PendingSignup)).all()) == 1
    gone = client.post("/auth/signup/verify", json={"signup_id": first["signup_id"], "code": code_in(outbox[0])})
    assert gone.status_code == 404


def test_nothing_is_saved_when_the_email_cannot_be_sent(client, db, monkeypatch):
    def fail(to, subject, body):
        raise mailer.MailError("smtp down")
    monkeypatch.setattr(mailer, "send_email", fail)
    res = client.post("/auth/signup", json=details())
    assert res.status_code == 503
    assert db.scalar(select(PendingSignup)) is None


@pytest.mark.parametrize("smtp_from, expected", [
    ("OrderWise <shop@gmail.com>", ("OrderWise", "shop@gmail.com")),
    ("OrderWise shop@gmail.com", ("OrderWise", "shop@gmail.com")),   # brackets forgotten
    ("shop@gmail.com", ("", "shop@gmail.com")),
    ("OrderWise", ("OrderWise", "user@gmail.com")),                 # name only: SMTP_USER's address
    ("", ("", "user@gmail.com")),
])
def test_sender_reads_smtp_from_in_any_common_form(monkeypatch, smtp_from, expected):
    monkeypatch.setattr(get_settings(), "smtp_from", smtp_from)
    monkeypatch.setattr(get_settings(), "smtp_user", "user@gmail.com")
    assert mailer.sender(get_settings()) == expected


def test_message_has_the_headers_gmail_requires(monkeypatch):
    monkeypatch.setattr(get_settings(), "smtp_from", "OrderWise shop@gmail.com")
    msg = mailer.build_message(get_settings(), "a@example.com", "Your OrderWise code: 123456", "code 123456")
    assert msg["From"] == "OrderWise <shop@gmail.com>"
    assert msg["Date"] and msg["Message-ID"].endswith("@gmail.com>")


def test_without_smtp_the_email_goes_to_the_log(caplog):
    with caplog.at_level("WARNING", logger="orderwise.mailer"):
        mailer.send_email("someone@example.com", "Your OrderWise code: 123456", "code 123456")
    assert "123456" in caplog.text and "someone@example.com" in caplog.text
