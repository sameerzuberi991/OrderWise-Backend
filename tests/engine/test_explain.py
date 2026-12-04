from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.engine.explain import describe_offer, discount_label, rs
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


def test_describe_category_offer_shows_the_date_in_pakistan_time():
    spices = offer(product_id=None, category="spices", discount_value=D("3"), min_qty=12,
                   ends_at=datetime(2026, 12, 25, 20, 0, tzinfo=timezone.utc))  # 01:00 PKT on the 26th
    assert describe_offer(spices, "All spices", targets_one_product=False) == (
        "3% off on all spices when you order 12 or more until 26 Dec.")
