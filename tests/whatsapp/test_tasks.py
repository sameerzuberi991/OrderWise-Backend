"""app.tasks.whatsapp_tasks, run inline as in every test (CELERY_EAGER=true): no worker."""
from datetime import datetime, timezone

from app.celery_app import celery_app
from app.tasks.whatsapp_tasks import process_inbound
from app.whatsapp import service
from app.whatsapp.types import InboundMessage


def test_the_worker_loads_the_whatsapp_tasks():
    assert "app.tasks.whatsapp_tasks" in celery_app.conf.include
    assert process_inbound.name in celery_app.tasks


def test_process_inbound_hands_the_message_to_one_service_function(monkeypatch):
    calls = []
    monkeypatch.setattr(service, "handle_inbound", lambda db, msg: calls.append((db, msg)))
    msg = InboundMessage(wamid="wamid.T1", from_phone="923001111111", text="haan",
                         ts=datetime(2026, 11, 30, 9, tzinfo=timezone.utc))

    process_inbound.delay(msg.model_dump(mode="json")).get(timeout=5)

    [(db, received)] = calls
    assert received == msg
    assert db is not None
