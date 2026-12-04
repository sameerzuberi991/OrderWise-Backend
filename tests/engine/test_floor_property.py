"""Property tests: the floor holds for any prices, quantities and offers.

Hypothesis generates hundreds of random scenarios per run (including edge cases
like Rs 0.01, a floor equal to the list price, 100% off and many stacked offers)
and shrinks any failure to the smallest example that still breaks the rule.
"""
from datetime import timedelta
from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from app.engine.money import ZERO, to_money
from app.engine.pricing import price_line
from app.engine.types import OfferFacts, PricedLine, ProductFacts
from tests.engine.builders import NOW, ctx

money = st.decimals(min_value=Decimal("0.01"), max_value=Decimal("100000"), places=2,
                    allow_nan=False, allow_infinity=False)
ratio = st.decimals(min_value=Decimal("0"), max_value=Decimal("1"), places=2)


@st.composite
def offers(draw, product_id: int) -> list[OfferFacts]:
    count = draw(st.integers(min_value=0, max_value=6))
    result = []
    for offer_id in range(1, count + 1):
        percent = draw(st.booleans())
        value = draw(st.decimals(min_value=Decimal("0.01"), max_value=Decimal("100"), places=2) if percent
                     else st.decimals(min_value=Decimal("0.01"), max_value=Decimal("200000"), places=2))
        result.append(OfferFacts(
            id=offer_id, name=f"offer {offer_id}", product_id=product_id, category=None,
            discount_type="percent" if percent else "flat", discount_value=value,
            min_qty=draw(st.integers(min_value=1, max_value=50)), segment=None,
            starts_at=NOW - timedelta(days=1), ends_at=None,
            stackable=draw(st.booleans()), active=True))
    return result


@st.composite
def scenarios(draw):
    list_price = draw(money)
    product = ProductFacts(id=1, name="p", category=None, list_price=list_price,
                           floor=to_money(list_price * draw(ratio)), stock=10_000, active=True)
    return product, draw(st.integers(min_value=1, max_value=1000)), draw(offers(product_id=1))


@settings(max_examples=500)
@given(scenarios())
def test_net_price_never_goes_below_the_floor(scenario):
    product, qty, offer_list = scenario
    line, _ = price_line(product, qty, offer_list, ctx())
    assert isinstance(line, PricedLine)
    assert product.floor <= line.net_price <= product.list_price
    assert line.net_price == to_money(line.net_price)  # always whole paisa


@settings(max_examples=500)
@given(scenarios())
def test_discounts_reported_add_up_to_what_was_given(scenario):
    product, qty, offer_list = scenario
    line, _ = price_line(product, qty, offer_list, ctx())
    assert all(a.discount_per_piece > ZERO for a in line.offers)
    assert sum((a.amount for a in line.offers), ZERO) == line.discount_total
    assert line.line_total + line.discount_total == to_money(product.list_price * line.qty)
