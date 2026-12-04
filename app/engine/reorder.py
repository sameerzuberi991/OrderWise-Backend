"""Reorder prediction: pure functions. No database, no network, no clock.

For each product a retailer buys regularly, the median gap between the days
they bought it says when they will run out next; the reminder goes a couple of
days before that. Medians, not averages, so one unusual order (a festival
stock-up, a week the shop was shut) does not move the prediction.

Policies (agreed 29-30 Nov 2026, details 1 Dec):
- At least 3 purchase days per product; fewer is not a pattern.
- Days are Pakistan days; several orders on one day count as one purchase.
- Gap and usual quantity are medians, rounded half up (7.5 days -> 8).
- Remind 2 days before the predicted date.
- Missed for more than 2 usual gaps past the due date = lapsed: no prediction.
"""
from collections import defaultdict
from collections.abc import Collection, Iterable
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise
from statistics import median

from app.engine.ports import PKT
from app.engine.types import OrderLine, ReorderPrediction

MIN_PURCHASES = 3
REMIND_DAYS_BEFORE = 2
LAPSED_AFTER_GAPS = 2


def _round_half_up(value: float | int) -> int:
    return int(Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def purchases_by_day(history: Iterable[OrderLine]) -> dict[int, dict[date, int]]:
    """product_id -> {Pakistan date: pieces bought that day}. Same-day orders merge."""
    bought: dict[int, dict[date, int]] = defaultdict(lambda: defaultdict(int))
    for line in history:
        bought[line.product_id][line.ordered_at.astimezone(PKT).date()] += line.qty
    return bought


def predict_reorder(history: Iterable[OrderLine], today: date) -> list[ReorderPrediction]:
    """One prediction per product bought regularly, soonest due first."""
    history = list(history)
    latest: dict[int, datetime] = {}
    for line in history:
        if line.product_id not in latest or line.ordered_at > latest[line.product_id]:
            latest[line.product_id] = line.ordered_at

    predictions = []
    for product_id, by_day in purchases_by_day(history).items():
        if len(by_day) < MIN_PURCHASES:
            continue
        days = sorted(by_day)
        gap = _round_half_up(median((b - a).days for a, b in pairwise(days)))
        due = days[-1] + timedelta(days=gap)
        if (today - due).days > LAPSED_AFTER_GAPS * gap:
            continue
        predictions.append(ReorderPrediction(
            product_id=product_id, purchases=len(days), median_gap_days=gap,
            usual_qty=max(1, _round_half_up(median(by_day[d] for d in days))),
            last_ordered_at=latest[product_id], last_ordered_on=days[-1], next_due_on=due, remind_on=due - timedelta(days=REMIND_DAYS_BEFORE)))
    return sorted(predictions, key=lambda p: (p.next_due_on, p.product_id))


def due_for_reminder(predictions: Iterable[ReorderPrediction], today: date,
                     already_reminded: Collection[tuple[int, date]]) -> list[ReorderPrediction]:
    """Predictions whose reminder day has come and that have not been reminded for
    this due date yet. `already_reminded` holds (product_id, due_on) pairs."""
    return [p for p in predictions
            if p.remind_on <= today and (p.product_id, p.next_due_on) not in already_reminded]
