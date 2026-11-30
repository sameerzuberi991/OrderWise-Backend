from decimal import Decimal

import pytest

from app.engine.money import percent_of, to_money


@pytest.mark.parametrize("raw, expected", [
    ("1.005", "1.01"),   # half up, not banker's rounding
    ("1.004", "1.00"),
    ("2.675", "2.68"),
    (7, "7.00"),
    (Decimal("614.4"), "614.40"),
])
def test_to_money_rounds_half_up_to_the_paisa(raw, expected):
    assert to_money(raw) == Decimal(expected)
    assert str(to_money(raw)) == expected


def test_to_money_refuses_floats():
    with pytest.raises(TypeError):
        to_money(0.1)


def test_percent_of():
    assert percent_of(Decimal("640.00"), Decimal("4")) == Decimal("25.60")
    assert percent_of(Decimal("99.99"), Decimal("12.5")) == Decimal("12.50")  # 12.49875 -> 12.50
