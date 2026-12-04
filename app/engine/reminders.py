"""The daily reorder-reminder run (demo part 2).

For every retailer who has opted in, the engine plans today's reminder (the
products about to run out, priced with today's offers); this module records it
and hands it to a delivery channel (app/engine/delivery.py): the in-app chat now,
WhatsApp later.

Delivery is at most once. Each retailer's reminder rows are reserved and
committed *before* the message is sent, then marked sent or failed. If the
worker dies in between, the rows stay "scheduled" and that due date is never
retried: a missed reminder is better than a duplicate one. The unique key on
(retailer, product, due date) also stops two workers sending the same one.

Each retailer runs in its own transaction, so one failure never stops the run.
"""
import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.contracts import SendResult
from app.db import SessionLocal
from app.engine.delivery import ReminderChannel, default_channel
from app.engine.ports import Clock, Explainer, utc_now
from app.engine.wiring import build_engine
from app.identity import retailer_context
from app.models import Reminder, Retailer

log = logging.getLogger("orderwise.engine.reminders")

Sessions = Callable[[], AbstractContextManager[Session]]


class ReminderRunSummary(BaseModel):
    checked: int = 0   # opted-in retailers looked at
    sent: int = 0
    skipped: int = 0   # nothing due, nothing orderable, already claimed, or no way to reach the shop
    failed: int = 0


def run_reminders(*, sessions: Sessions = SessionLocal, clock: Clock = utc_now,
                  channel: ReminderChannel | None = None, explainer: Explainer | None = None,
                  retailer_id: int | None = None) -> ReminderRunSummary:
    """Send today's reminders to every opted-in retailer (or just `retailer_id`)."""
    channel = channel or default_channel()
    summary = ReminderRunSummary()
    now = clock()
    with sessions() as db:
        query = select(Retailer.id).where(Retailer.whatsapp_opt_in_at.is_not(None),
                                          Retailer.whatsapp_opt_in_at <= now).order_by(Retailer.id)
        if retailer_id is not None:
            query = query.where(Retailer.id == retailer_id)
        retailer_ids = list(db.scalars(query))

    for rid in retailer_ids:
        summary.checked += 1
        try:
            result = _remind_one(rid, sessions=sessions, clock=clock, channel=channel, explainer=explainer)
        except Exception:
            log.exception("reminder run failed for retailer %s", rid)
            result = "failed"
        setattr(summary, result, getattr(summary, result) + 1)
    log.info("reminder run (%s): %s", channel.name, summary.model_dump())
    return summary


def _remind_one(retailer_id: int, *, sessions: Sessions, clock: Clock, channel: ReminderChannel,
                explainer: Explainer | None) -> str:
    with sessions() as db:
        retailer = db.get(Retailer, retailer_id)
        engine = build_engine(db, explainer=explainer, clock=clock)
        plan = engine.plan_reminder(retailer_context(retailer, db))
        if plan is None:
            return "skipped"

        # 1. reserve: the trace and the reminder rows, committed before anything is sent
        trace_id = UUID(plan.decision.trace_id)
        rows = [Reminder(retailer_id=retailer_id, product_id=p.product_id, due_on=p.next_due_on,
                         remind_on=p.remind_on, status="scheduled", trace_id=trace_id) for p in plan.due]
        db.add_all(rows)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            log.info("reminders for retailer %s were already claimed", retailer_id)
            return "skipped"

        # 2. deliver, then 3. record what happened
        try:
            sent = channel.deliver(db, retailer, plan)
        except Exception:
            log.exception("delivering the reminder to retailer %s over %s failed", retailer_id, channel.name)
            db.rollback()
            sent = SendResult(ok=False, provider=channel.name, error="delivery raised")
        for row in rows:
            row.status = "sent" if sent is not None and sent.ok else "failed"
            row.message_id = sent.message_id if sent is not None else None
            row.sent_at = clock() if sent is not None and sent.ok else None
        db.commit()
        if sent is None:
            log.info("retailer %s cannot be reached over %s; reminder not sent", retailer_id, channel.name)
            return "skipped"
        if not sent.ok:
            log.warning("reminder to retailer %s not delivered over %s: %s", retailer_id, channel.name, sent.error)
            return "failed"
        return "sent"
