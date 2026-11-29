from tests.conftest import RETAILER_PHONE, TEST_PIN


def test_health(client):
    assert client.get("/").json()["ok"] is True
    assert client.get("/health").json() == {"ok": True, "database": "up"}


def test_login_returns_token_and_user(client):
    res = client.post("/auth/login", json={"phone": RETAILER_PHONE, "pin": TEST_PIN})
    body = res.json()
    assert res.status_code == 200
    assert body["token_type"] == "bearer"
    assert body["user"]["role"] == "retailer"
    assert body["user"]["retailer_id"] is not None
    assert body["user"]["name"] == "Bismillah Kiryana Store"


def test_login_accepts_local_phone_formats(client):
    for phone in ("+92 300 1111111", "0300-1111111"):
        assert client.post("/auth/login", json={"phone": phone, "pin": TEST_PIN}).status_code == 200


def test_login_rejects_wrong_pin_and_unknown_phone(client):
    wrong_pin = client.post("/auth/login", json={"phone": RETAILER_PHONE, "pin": "0000"})
    unknown = client.post("/auth/login", json={"phone": "923009999999", "pin": TEST_PIN})
    assert wrong_pin.status_code == unknown.status_code == 401
    assert wrong_pin.json() == unknown.json()  # no hint about which part was wrong


def test_me_needs_a_valid_token(client, retailer_auth):
    assert client.get("/auth/me").status_code == 401
    assert client.get("/auth/me", headers={"Authorization": "Bearer nonsense"}).status_code == 401
    assert client.get("/auth/me", headers=retailer_auth).json()["phone"] == RETAILER_PHONE


def test_retailer_sees_only_their_own_profile(client, retailer_auth):
    me = client.get("/retailers/me", headers=retailer_auth)
    assert me.status_code == 200
    assert me.json()["phone"] == RETAILER_PHONE
    assert client.get("/retailers", headers=retailer_auth).status_code == 403


def test_distributor_sees_all_retailers_but_has_no_retailer_profile(client, distributor_auth):
    everyone = client.get("/retailers", headers=distributor_auth)
    assert everyone.status_code == 200
    from app.seed import RETAILERS
    assert len(everyone.json()) == len(RETAILERS)
    assert client.get("/retailers/me", headers=distributor_auth).status_code == 403


def test_deactivated_user_is_locked_out(client, db, retailer_auth):
    from sqlalchemy import update

    from app.models import User
    db.execute(update(User).where(User.phone == RETAILER_PHONE).values(active=False))
    db.commit()
    assert client.get("/auth/me", headers=retailer_auth).status_code == 401
    assert client.post("/auth/login", json={"phone": RETAILER_PHONE, "pin": TEST_PIN}).status_code == 401


def test_demo_login_only_in_development(client, db):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.db import get_db
    from app.routers.dev import demo_router
    from tests.conftest import RETAILER_PHONE

    # the main app (ENV=test) does not have it
    assert client.post("/dev/demo-login", json={"role": "retailer"}).status_code == 404

    app = FastAPI()
    app.include_router(demo_router)
    app.dependency_overrides[get_db] = lambda: db
    demo = TestClient(app)
    r = demo.post("/dev/demo-login", json={"role": "retailer"}).json()
    assert r["user"]["phone"] == RETAILER_PHONE and r["user"]["role"] == "retailer"
    d = demo.post("/dev/demo-login", json={"role": "distributor"}).json()
    assert d["user"]["role"] == "distributor"
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {d['access_token']}"}).json()["role"] == "distributor"
    assert demo.post("/dev/demo-login", json={"role": "admin"}).status_code == 422
