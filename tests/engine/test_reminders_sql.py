"""The daily reminder run against the seeded database: reserve, deliver, record.
Delivery goes through a channel (in-app chat now, WhatsApp later); a fake one here."""
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.contracts import SendResult
from app.engine import reminders
from app.engine.delivery import InAppChannel, WhatsAppChannel, WhatsAppTemplate
from app.engine.explain import REMINDER_TEMPLATE
from app.engine.reminders import run_reminders
from app.models import DecisionTrace, Reminder, Retailer
from tests.conftest import RETAILER_PHONE

# The seed's demo shop orders every 7 days and last ordered "today", so six days on
# its usual products are due for a reminder.
LATER = datetime.now(timezone.utc) + timedelta(days=6)


class FakeChannel:
    name = "fake"

    def __init__(self, result: SendResult | None = SendResult(ok=True, provider="fake", message_id="m-1"),
                 error: Exception | None = None):
        self.result, self.error = result, error
        self.delivered: list = []

    def deliver(self, db, retailer, plan):
        self.delivered.append((retailer, plan))
        if self.error:
            raise self.error
        return self.result


@pytest.fixture()
def shop(db):
    return db.scalar(select(Retailer).where(Retailer.phone == RETAILER_PHONE))


def _reminders(db, shop):
    db.expire_all()
    return db.scalars(select(Reminder).where(Reminder.retailer_id == shop.id)).all()


def _run(channel, shop, clock=lambda: LATER):
    return run_reminders(clock=clock, channel=channel, retailer_id=shop.id)


def test_one_message_with_every_due_product_then_rows_marked_sent(db, shop):
    channel = FakeChannel()
    summary = _run(channel, shop)

    assert summary.model_dump() == {"checked": 1, "sent": 1, "skipped": 0, "failed": 0}
    [(retailer, plan)] = channel.delivered
    assert retailer.id == shop.id
    assert plan.message.text.startswith("Assalam o Alaikum Bismillah Kiryana Store!\nLagta hai aap ka yeh stock")

    rows = _reminders(db, shop)
    assert rows and {r.status for r in rows} == {"sent"}
    assert {r.message_id for r in rows} == {"m-1"} and len({r.trace_id for r in rows}) == 1
    trace = db.get(DecisionTrace, rows[0].trace_id)
    assert trace.action == "send_reminder"
    assert trace.explanation == plan.message.text == plan.decision.explanation  # what the shop reads
    filled = REMINDER_TEMPLATE  # the WhatsApp form fills the same template to the same text
    for number, value in enumerate(plan.message.params, start=1):
        filled = filled.replace("{{" + str(number) + "}}", value)
    assert filled == plan.message.text


def test_a_second_run_the_same_day_sends_nothing(db, shop):
    _run(FakeChannel(), shop)
    again = FakeChannel()
    assert _run(again, shop).skipped == 1 and again.delivered == []


@pytest.mark.parametrize("channel", [
    FakeChannel(result=SendResult(ok=False, provider="app", error="database refused the row")),
    FakeChannel(error=ConnectionError("down")),
])
def test_failed_deliveries_are_recorded_and_never_retried(db, shop, channel):
    assert _run(channel, shop).failed == 1
    assert {r.status for r in _reminders(db, shop)} == {"failed"}
    assert _run(FakeChannel(), shop).skipped == 1


def test_a_shop_the_channel_cannot_reach_is_skipped_and_not_retried(db, shop):
    assert _run(FakeChannel(result=None), shop).skipped == 1  # e.g. no app login
    assert {r.status for r in _reminders(db, shop)} == {"failed"}


def test_shops_that_have_not_opted_in_are_never_messaged(db, shop):
    shop.whatsapp_opt_in_at = None
    db.commit()
    channel = FakeChannel()
    assert _run(channel, shop).checked == 0 and channel.delivered == []


def test_nothing_due_today_means_no_message(db, shop):
    channel = FakeChannel()
    assert _run(channel, shop, clock=lambda: datetime.now(timezone.utc)).skipped == 1
    assert channel.delivered == []


# ---------------------------------------------------------------- the two real channels
def test_in_app_channel_sends_the_whole_text_and_leaves_the_quote_waiting(db, shop):
    calls = []

    def send_proactive(db_, retailer, text, decision=None):
        calls.append((retailer.id, text, decision))
        return SendResult(ok=True, provider="app", message_id="42")

    assert _run(InAppChannel(send_proactive), shop).sent == 1
    [(retailer_id, text, decision)] = calls
    assert retailer_id == shop.id and text.startswith("Assalam o Alaikum") and "\n" in text
    assert decision.action.value == "send_reminder" and decision.items  # "haan" places exactly this


def test_whatsapp_channel_sends_the_template_with_its_five_values(db, shop):
    sent: list[tuple[str, WhatsAppTemplate]] = []

    def send_template(phone, template):
        sent.append((phone, template))
        return SendResult(ok=True, provider="meta", message_id="wamid.1")

    assert _run(WhatsAppChannel(send_template), shop).sent == 1
    [(phone, template)] = sent
    assert phone == RETAILER_PHONE
    assert (template.name, template.language, len(template.params)) == ("reorder_reminder", "ur", 5)
    assert template.params[0] == "Bismillah Kiryana Store"
    assert all("\n" not in p for p in template.params)


def test_whatsapp_channel_not_wired_fails_safely(db, shop):
    assert _run(WhatsAppChannel(), shop).failed == 1
    assert {r.status for r in _reminders(db, shop)} == {"failed"}


def test_dev_endpoint_runs_the_job_as_of_a_given_day(client, distributor_auth, db, shop, monkeypatch):
    channel = FakeChannel()
    monkeypatch.setattr(reminders, "default_channel", lambda: channel)
    as_of = LATER.astimezone(timezone(timedelta(hours=5))).date().isoformat()
    res = client.post("/dev/run-reminders", headers=distributor_auth, json={"retailer_id": shop.id, "as_of": as_of})
    assert res.status_code == 200, res.text
    assert res.json()["sent"] == 1 and len(channel.delivered) == 1
    assert all(r.due_on >= date.fromisoformat(as_of) - timedelta(days=2) for r in _reminders(db, shop))


def test_trace_explorer_lists_filters_and_opens_a_decision(client, distributor_auth, retailer_auth, db, shop,
                                                            monkeypatch):
    channel = FakeChannel()
    monkeypatch.setattr(reminders, "default_channel", lambda: channel)
    as_of = LATER.astimezone(timezone(timedelta(hours=5))).date().isoformat()
    client.post("/dev/run-reminders", headers=distributor_auth, json={"retailer_id": shop.id, "as_of": as_of})
    [trace_id] = {r.trace_id for r in _reminders(db, shop)}

    page = client.get("/traces", headers=distributor_auth, params={"action": "send_reminder"})
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["total"] >= 1 and "send_reminder" in body["actions"]
    assert all(t["action"] == "send_reminder" for t in body["traces"])
    assert str(trace_id) in {t["id"] for t in body["traces"]}
    assert client.get("/traces", headers=distributor_auth, params={"retailer_id": 999999}).json()["total"] == 0
    assert client.get("/traces", headers=distributor_auth, params={"on": "2001-01-01"}).json()["total"] == 0

    detail = client.get(f"/traces/{trace_id}", headers=distributor_auth)
    assert detail.status_code == 200, detail.text
    trace = detail.json()
    assert trace["action"] == "send_reminder" and trace["explanation"] and trace["rules_fired"]
    assert trace["retailer"] == shop.name and trace["inputs"]

    assert client.get("/traces", headers=retailer_auth).status_code == 403
    assert client.get(f"/traces/{trace_id}", headers=retailer_auth).status_code == 403
    assert client.get("/traces/00000000-0000-0000-0000-000000000000", headers=distributor_auth).status_code == 404
