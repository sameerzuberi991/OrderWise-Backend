"""Reorder prediction: pure functions, dates in Pakistan time."""
from datetime import date, datetime, timedelta, timezone

from app.engine.reorder import due_for_reminder, predict_reorder
from app.engine.types import OrderLine

PKT = timezone(timedelta(hours=5))


def bought(product_id: int, *days_and_qty: tuple[str, int], hour_pkt: int = 11) -> list[OrderLine]:
    """Order lines for one product, each at `hour_pkt` o'clock Pakistan time on the given day."""
    return [OrderLine(order_id=i, product_id=product_id, qty=qty,
                      ordered_at=datetime.fromisoformat(day).replace(hour=hour_pkt, tzinfo=PKT))
            for i, (day, qty) in enumerate(days_and_qty, start=1)]


def test_worked_example_from_the_map():
    history = bought(11, ("2026-11-02", 48), ("2026-11-11", 48), ("2026-11-20", 48))
    [p] = predict_reorder(history, today=date(2026, 11, 25))
    assert (p.median_gap_days, p.usual_qty, p.last_ordered_on) == (9, 48, date(2026, 11, 20))
    assert (p.next_due_on, p.remind_on) == (date(2026, 11, 29), date(2026, 11, 27))
    assert p.purchases == 3


def test_medians_ignore_one_unusual_order():
    history = bought(9, ("2026-10-05", 12), ("2026-10-12", 12), ("2026-11-11", 96),  # festival stock-up
                     ("2026-11-18", 12), ("2026-11-25", 12))
    [p] = predict_reorder(history, today=date(2026, 11, 26))
    assert (p.median_gap_days, p.usual_qty) == (7, 12)  # gaps 7, 30, 7, 7


def test_fewer_than_three_purchase_days_is_not_a_pattern():
    assert predict_reorder(bought(9, ("2026-11-02", 12), ("2026-11-09", 12)), today=date(2026, 11, 10)) == []


def test_orders_on_the_same_day_count_as_one_purchase():
    history = bought(9, ("2026-11-02", 6), ("2026-11-02", 6), ("2026-11-09", 12), ("2026-11-16", 12))
    [p] = predict_reorder(history, today=date(2026, 11, 17))
    assert (p.purchases, p.usual_qty, p.median_gap_days) == (3, 12, 7)


def test_days_are_pakistan_days():
    # 20:00 UTC on 2 Nov is 01:00 on 3 Nov in Karachi
    late = [OrderLine(1, 9, datetime(2026, 11, 2, 20, 0, tzinfo=timezone.utc), 12)]
    history = late + bought(9, ("2026-11-10", 12), ("2026-11-17", 12))
    [p] = predict_reorder(history, today=date(2026, 11, 18))
    assert p.median_gap_days == 7  # gaps 7 (3 -> 10 Nov) and 7, not 8 and 7


def test_half_day_median_rounds_up():
    history = bought(9, ("2026-11-01", 12), ("2026-11-08", 12), ("2026-11-16", 12))  # gaps 7 and 8
    [p] = predict_reorder(history, today=date(2026, 11, 17))
    assert p.median_gap_days == 8


def test_lapsed_products_are_not_predicted():
    history = bought(9, ("2026-10-01", 12), ("2026-10-08", 12), ("2026-10-15", 12))  # due 22 Oct
    assert predict_reorder(history, today=date(2026, 11, 5)) != []   # 14 days late: two gaps
    assert predict_reorder(history, today=date(2026, 11, 6)) == []   # 15 days late: lapsed


def test_predictions_come_soonest_due_first():
    history = (bought(11, ("2026-11-02", 48), ("2026-11-11", 48), ("2026-11-20", 48))    # due 29 Nov
               + bought(9, ("2026-11-10", 12), ("2026-11-17", 12), ("2026-11-24", 12)))  # due 1 Dec
    assert [p.product_id for p in predict_reorder(history, today=date(2026, 11, 25))] == [11, 9]


def test_due_for_reminder_skips_future_and_already_reminded():
    history = (bought(11, ("2026-11-02", 48), ("2026-11-11", 48), ("2026-11-20", 48))    # remind 27 Nov
               + bought(9, ("2026-11-10", 12), ("2026-11-17", 12), ("2026-11-24", 12)))  # remind 29 Nov
    predictions = predict_reorder(history, today=date(2026, 11, 27))
    assert [p.product_id for p in due_for_reminder(predictions, date(2026, 11, 27), set())] == [11]
    assert due_for_reminder(predictions, date(2026, 11, 27), {(11, date(2026, 11, 29))}) == []
    assert [p.product_id for p in due_for_reminder(predictions, date(2026, 11, 29), set())] == [11, 9]
