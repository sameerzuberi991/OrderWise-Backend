"""Money helpers for the engine.

Every rupee amount the engine produces goes through `to_money`, so rounding is
identical everywhere: half up, to the paisa. Floats are refused outright,
because binary floats cannot represent most rupee amounts exactly.
"""
from decimal import ROUND_HALF_UP, Decimal

PAISA = Decimal("0.01")
ZERO = Decimal("0.00")
HUNDRED = Decimal(100)


def to_money(value: Decimal | int | str) -> Decimal:
    """Round to the paisa, half up: 1.005 -> 1.01, 1.004 -> 1.00."""
    if isinstance(value, float):
        raise TypeError("money must be Decimal, int or str, never float")
    return Decimal(value).quantize(PAISA, rounding=ROUND_HALF_UP)


def percent_of(amount: Decimal, percent: Decimal) -> Decimal:
    """`percent`% of `amount`, rounded to the paisa."""
    return to_money(amount * percent / HUNDRED)
