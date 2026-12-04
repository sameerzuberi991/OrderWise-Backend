"""One test per pricing rule. Pure functions: no database, no network."""
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from app.engine.ports import PKT
from app.engine.pricing import offer_beneficiaries, price_basket, price_line
from app.engine.rules import LineSkip
from app.engine.types import EngineFacts, LineInput, OfferFacts, PricedLine, PricingContext, SkippedLine
from tests.engine.builders import NOW, ctx, offer, product

D = Decimal


def priced(product_, qty, offers, context=None) -> tuple[PricedLine, list[str]]:
    line, fired = price_line(product_, qty, offers, context or ctx())
    assert isinstance(line, PricedLine), line
    return line, fired


# ---------------------------------------------------------------- list price and a single offer
def test_no_offer_sells_at_list_price():
    line, fired = priced(product(), 24, [])
    assert line.net_price == D("640.00")
    assert line.line_total == D("15360.00")
    assert line.offers == ()
    assert fired == ["list_price:14"]


def test_product_offer_applies_and_is_traced_in_order():
    line, fired = priced(product(), 24, [offer()])
    assert line.net_price == D("614.40")
    assert line.line_total == D("14745.60")
    assert line.discount_total == D("614.40")
    assert [(a.offer_id, a.discount_per_piece, a.amount) for a in line.offers] == [(7, D("25.60"), D("614.40"))]
    assert fired == ["list_price:14", "offer_match:7", "offer_pick:7:best_single", "floor_ok:14"]


def test_rounding_is_per_piece_so_totals_add_up():
    line, _ = priced(product(list_price=D("99.99"), floor=D("50.00")), 3, [offer(discount_value=D("12.5"))])
    assert line.net_price == D("87.49")         # 12.5% of 99.99 = 12.49875 -> 12.50
    assert line.line_total == D("262.47")
    assert line.discount_total == line.offers[0].amount == D("37.50")


# ---------------------------------------------------------------- which offers target a line
def test_category_offer_applies_and_other_categories_are_not_logged():
    line, fired = priced(product(), 1, [offer(id=7, product_id=None, category="detergent"),
                                        offer(id=8, product_id=None, category="tea")])
    assert [a.offer_id for a in line.offers] == [7]
    assert not any(":8" in rule for rule in fired)


def test_offer_on_everything_applies():
    line, _ = priced(product(), 1, [offer(product_id=None, category=None)])
    assert line.net_price == D("614.40")


def test_offer_for_another_product_is_ignored_silently():
    line, fired = priced(product(), 24, [offer(product_id=99)])
    assert line.net_price == D("640.00")
    assert fired == ["list_price:14"]


# ---------------------------------------------------------------- near misses
@pytest.mark.parametrize("qty, applies", [(23, False), (24, True)])
def test_min_qty_counts_pieces_on_the_line(qty, applies):
    line, fired = priced(product(), qty, [offer(min_qty=24)])
    assert (line.net_price < D("640.00")) is applies
    assert ("offer_skip:7:min_qty" in fired) is (not applies)


@pytest.mark.parametrize("starts, ends, reason", [
    (NOW + timedelta(minutes=1), None, "not_started"),
    (NOW - timedelta(days=1), NOW, "expired"),          # ends_at is exclusive
    (NOW - timedelta(days=1), NOW - timedelta(seconds=1), "expired"),
    (NOW, None, None),                                  # starts_at is inclusive
    (NOW - timedelta(days=1), NOW + timedelta(seconds=1), None),
])
def test_offer_date_window(starts, ends, reason):
    _, fired = priced(product(), 1, [offer(starts_at=starts, ends_at=ends)])
    if reason:
        assert f"offer_skip:7:{reason}" in fired
    else:
        assert "offer_match:7" in fired


@pytest.mark.parametrize("offer_segment, retailer_segment, applies", [
    ("gold", "regular", False),
    ("gold", "gold", True),
    ("gold", None, False),
    (None, None, True),
])
def test_offer_segment(offer_segment, retailer_segment, applies):
    _, fired = priced(product(), 1, [offer(segment=offer_segment)], ctx(segment=retailer_segment))
    assert ("offer_match:7" in fired) is applies
    assert ("offer_skip:7:segment" in fired) is (not applies)


def test_inactive_offer_is_a_near_miss():
    line, fired = priced(product(), 1, [offer(active=False)])
    assert line.net_price == D("640.00")
    assert "offer_skip:7:inactive" in fired


# ---------------------------------------------------------------- clashes and stacking
def test_clash_keeps_the_offer_that_saves_the_most():
    four_percent = offer(id=7)                                             # 25.60 per piece
    flat_thirty = offer(id=9, discount_type="flat", discount_value=D("30"))  # 30.00 per piece
    line, fired = priced(product(), 1, [four_percent, flat_thirty])
    assert [a.offer_id for a in line.offers] == [9]
    assert line.net_price == D("610.00")
    assert "offer_pick:9:best_single" in fired and "offer_pick:7:best_single" not in fired


def test_clash_tie_goes_to_the_lowest_offer_id():
    five_percent = offer(id=9, discount_value=D("5"))                          # 32.00
    flat_32 = offer(id=3, discount_type="flat", discount_value=D("32"))        # 32.00
    line, _ = priced(product(), 1, [five_percent, flat_32])
    assert [a.offer_id for a in line.offers] == [3]


def test_stackable_percent_offers_add_up_on_the_list_price():
    item = product(list_price=D("100.00"), floor=D("50.00"))
    line, fired = priced(item, 1, [offer(id=7, discount_value=D("5")),
                                   offer(id=8, discount_value=D("3"), stackable=True),
                                   offer(id=6, discount_value=D("2"))])  # loses to 5%
    assert line.net_price == D("92.00")  # 5% + 3% of 100, not compounded
    assert [(a.offer_id, a.discount_per_piece) for a in line.offers] == [(7, D("5.00")), (8, D("3.00"))]
    assert fired[-3:] == ["offer_pick:7:best_single", "offer_pick:8:stacked", "floor_ok:14"]


def test_flat_offer_larger_than_the_price_cannot_go_negative():
    line, _ = priced(product(list_price=D("100.00"), floor=D("0.00")), 1,
                     [offer(discount_type="flat", discount_value=D("150"))])
    assert line.net_price == D("0.00")
    assert line.offers[0].discount_per_piece == D("100.00")


# ---------------------------------------------------------------- the floor
def test_floor_clamps_the_discount_and_drops_offers_with_nothing_left():
    item = product(list_price=D("100.00"), floor=D("90.00"))
    line, fired = priced(item, 2, [offer(id=7, discount_value=D("15")),
                                   offer(id=8, discount_type="flat", discount_value=D("5"), stackable=True)])
    assert line.net_price == D("90.00")
    assert line.floor_clamped
    assert [(a.offer_id, a.discount_per_piece, a.amount) for a in line.offers] == [(7, D("10.00"), D("20.00"))]
    assert fired[-2:] == ["offer_dropped:8:floor", "floor_clamped:14"]


def test_floor_equal_to_list_price_allows_no_discount():
    line, fired = priced(product(floor=D("640.00")), 24, [offer()])
    assert line.net_price == D("640.00")
    assert line.offers == ()
    assert "offer_dropped:7:floor" in fired


def test_missing_floor_means_no_offer():
    line, fired = priced(product(floor=None), 24, [offer()])
    assert line.net_price == D("640.00")
    assert fired == ["list_price:14", "floor_missing:14"]


def test_floor_above_list_price_is_bad_data_and_means_no_offer():
    line, fired = priced(product(floor=D("700.00")), 24, [offer()])
    assert line.net_price == D("640.00")
    assert fired == ["list_price:14", "floor_invalid:14"]


# ---------------------------------------------------------------- availability
@pytest.mark.parametrize("overrides, reason", [
    (dict(active=False), LineSkip.INACTIVE),
    (dict(stock=0), LineSkip.OUT_OF_STOCK),
])
def test_unavailable_product_is_skipped_with_a_reason(overrides, reason):
    line, fired = price_line(product(**overrides), 24, [offer()], ctx())
    assert line == SkippedLine(14, 24, reason)
    assert fired == [f"skip:14:{reason}"]


def test_quantity_above_stock_is_capped_before_min_qty_is_checked():
    line, fired = priced(product(stock=10), 24, [offer(min_qty=12)])
    assert line.qty == 10
    assert line.net_price == D("640.00")
    assert fired == ["stock_capped:14:10", "list_price:14", "offer_skip:7:min_qty"]


# ---------------------------------------------------------------- the basket
def test_basket_merges_duplicates_keeps_order_and_skips_unknown_products():
    tea = product(id=21, name="Tapal Danedar 190g", category="tea", list_price=D("300.00"), floor=D("255.00"))
    facts = EngineFacts(products={14: product(), 21: tea}, offers=(offer(),))
    basket = price_basket([LineInput(14, 12), LineInput(21, 2), LineInput(14, 12), LineInput(99, 1)], facts, ctx())

    assert [(l.product.id, l.qty, l.line_total) for l in basket.lines] == [
        (14, 24, D("14745.60")), (21, 2, D("600.00"))]
    assert basket.total == D("15345.60")
    assert basket.skipped == (SkippedLine(99, 1, LineSkip.UNKNOWN),)
    assert basket.rules_fired == ("list_price:14", "offer_match:7", "offer_pick:7:best_single", "floor_ok:14",
                                  "list_price:21", "skip:99:unknown")


# ---------------------------------------------------------------- which products an offer really discounts
def test_offer_counts_only_products_it_would_really_discount():
    spice = offer(id=3, name="3% off all spices", product_id=None, category="spices", min_qty=12)
    products = [
        product(id=1, category="spices", list_price=D("150.00"), floor=D("128.00")),            # counts
        product(id=2, category="spices", list_price=D("150.00"), floor=None),                   # no floor
        product(id=3, category="spices", list_price=D("150.00"), floor=D("150.00")),            # floor at list
        product(id=4, category="spices", list_price=D("150.00"), floor=D("128.00"), stock=10),  # short of 12
        product(id=5, category="spices", list_price=D("150.00"), floor=D("128.00"), active=False),
        product(id=6, category="tea", list_price=D("150.00"), floor=D("128.00")),               # not targeted
    ]
    assert [p.id for p in offer_beneficiaries(spice, products, ctx())] == [1]


def test_offer_outside_its_dates_or_segment_discounts_nothing():
    products = [product()]
    assert offer_beneficiaries(offer(segment="gold"), products, ctx(segment="regular")) == ()
    assert offer_beneficiaries(offer(ends_at=NOW), products, ctx()) == ()
    assert offer_beneficiaries(offer(), products, ctx()) == (product(),)


# ---------------------------------------------------------------- invariants on the inputs
def test_line_quantity_must_be_positive():
    with pytest.raises(ValueError):
        LineInput(14, 0)


def test_pricing_time_must_be_timezone_aware():
    with pytest.raises(ValueError):
        PricingContext(segment=None, now=datetime(2026, 12, 1, 9, 0))


@pytest.mark.parametrize("overrides", [
    dict(discount_value=D("0")),
    dict(discount_value=D("120")),                       # percent over 100
    dict(min_qty=0),
    dict(starts_at=datetime(2026, 11, 1)),               # naive date
])
def test_offer_facts_reject_impossible_offers(overrides):
    with pytest.raises(ValueError):
        offer(**overrides)


def test_offer_facts_allow_a_flat_discount_over_100_rupees():
    assert isinstance(offer(discount_type="flat", discount_value=D("120")), OfferFacts)


def test_a_product_past_its_due_date_is_never_priced():
    today = NOW.astimezone(PKT).date()
    line, fired = price_line(product(expiry_date=today - timedelta(days=1)), 5, [offer()], ctx())
    assert line == SkippedLine(14, 5, LineSkip.EXPIRED) and fired == ["skip:14:expired"]


def test_a_product_due_today_is_still_sold():
    today = NOW.astimezone(PKT).date()
    line, _ = price_line(product(expiry_date=today), 5, [], ctx())
    assert isinstance(line, PricedLine)


def test_an_offer_is_never_listed_for_an_expired_product():
    expired = product(expiry_date=NOW.astimezone(PKT).date() - timedelta(days=1))
    assert offer_beneficiaries(offer(), [expired], ctx()) == ()
