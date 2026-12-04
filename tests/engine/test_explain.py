from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.contracts import DecisionTrace, Language, TraceKind
from app.engine.explain import TemplateExplainer, describe_offer, discount_label, rs
from tests.engine.builders import offer

D = Decimal


@pytest.mark.parametrize("amount, text", [
    ("14745.60", "Rs 14,745.60"), ("600.00", "Rs 600"), (D("0.50"), "Rs 0.50"), ("1234567", "Rs 1,234,567")])
def test_rs(amount, text):
    assert rs(amount) == text


def test_discount_label():
    assert discount_label(offer(discount_value=D("5.00"))) == "5% off"
    assert discount_label(offer(discount_value=D("2.50"))) == "2.5% off"
    assert discount_label(offer(discount_type="flat", discount_value=D("30.00"))) == "Rs 30 off each"


def test_describe_product_offer_with_every_condition():
    tea = offer(discount_type="flat", discount_value=D("30"), min_qty=4, segment="gold",
                ends_at=datetime(2026, 12, 25, 18, 0, tzinfo=timezone.utc))  # 23:00 PKT, still the 25th
    assert describe_offer(tea, "Danedar Black Tea 190g", targets_one_product=True) == (
        "Rs 30 off each on Danedar Black Tea 190g when you order 4 or more "
        "because you are a gold retailer until 25 Dec.")


def _reorder_trace(today: str, last: str, due: str) -> DecisionTrace:
    return DecisionTrace(kind=TraceKind.engine, action="send_reminder", outcome={
        "action": "send_reminder", "today": today,
        "prediction": {"product_id": 11, "name": "Danedar Black Tea 190g", "purchases": 5, "median_gap_days": 7,
                       "usual_qty": 48, "last_ordered_on": last, "next_due_on": due, "remind_on": due}})


@pytest.mark.parametrize("today, last, due, text", [
    ("2026-12-01", "2026-11-28", "2026-12-05",
     "Aap aam tor par har 7 din baad Danedar Black Tea 190g mangwate hain, takreeban 48. "
     "Aakhri order 3 din pehle kiya tha, is liye 5 Dec tak stock khatam ho sakta hai."),
    ("2026-12-01", "2026-11-30", "2026-12-01",
     "Aap aam tor par har 7 din baad Danedar Black Tea 190g mangwate hain, takreeban 48. "
     "Aakhri order kal kiya tha, is liye aaj stock khatam ho sakta hai."),
    ("2026-12-01", "2026-11-20", "2026-11-27",
     "Aap aam tor par har 7 din baad Danedar Black Tea 190g mangwate hain, takreeban 48. "
     "Aakhri order 11 din pehle kiya tha, is liye stock khatam hone wala hai."),
])
def test_reorder_explanation_in_roman_urdu(today, last, due, text):
    explained = TemplateExplainer().explain(_reorder_trace(today, last, due), Language.roman_ur)
    assert explained.text == text
    assert (explained.model, explained.prompt_version) == (None, "explain-template-v1")


def test_reorder_explanation_in_english_when_already_overdue():
    text = TemplateExplainer().explain(_reorder_trace("2026-12-01", "2026-12-01", "2026-11-30"), Language.en).text
    assert text == ("You usually order Danedar Black Tea 190g every 7 days, about 48 at a time. "
                    "Last ordered today, so you may be running low already.")


def test_describe_category_offer_shows_the_date_in_pakistan_time():
    spices = offer(product_id=None, category="spices", discount_value=D("3"), min_qty=12,
                   ends_at=datetime(2026, 12, 25, 20, 0, tzinfo=timezone.utc))  # 01:00 PKT on the 26th
    assert describe_offer(spices, "All spices", targets_one_product=False) == (
        "3% off on all spices when you order 12 or more until 26 Dec.")
