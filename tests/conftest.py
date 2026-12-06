"""Tests run on an in-memory SQLite database: no Postgres, Redis or network needed."""
import os
import tempfile

os.environ.update({
    "ENV": "test",
    "DATABASE_URL": "sqlite://",
    "CELERY_EAGER": "true",
    "GROQ_API_KEY": "",  # never call Groq from tests, even with a key in .env
    "ANTHROPIC_API_KEY": "",        # ... nor Claude
    "LLM_PROVIDERS": "groq",
    "SMTP_HOST": "",                # never send email from tests, even with Gmail set in .env
    "DISTRIBUTOR_SIGNUP_CODE": "",  # tests set their own
    "JWT_SECRET": "test-secret-test-secret-test-secret-0000",
    "UPLOAD_DIR": tempfile.mkdtemp(prefix="orderwise-uploads-"),
})

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import Base, SessionLocal, get_engine  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import DISTRIBUTOR_PHONE, seed  # noqa: E402

TEST_PIN = "4321"
RETAILER_PHONE = "923001111111"


@pytest.fixture()
def db():
    Base.metadata.drop_all(get_engine())
    Base.metadata.create_all(get_engine())
    with SessionLocal() as session:
        seed(session, demo_phone=RETAILER_PHONE, pin=TEST_PIN)
        yield session


@pytest.fixture()
def client(db):
    return TestClient(app)


def _login(client, phone):
    res = client.post("/auth/login", json={"phone": phone, "pin": TEST_PIN})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


@pytest.fixture()
def retailer_auth(client):
    return _login(client, RETAILER_PHONE)


@pytest.fixture()
def distributor_auth(client):
    return _login(client, DISTRIBUTOR_PHONE)
