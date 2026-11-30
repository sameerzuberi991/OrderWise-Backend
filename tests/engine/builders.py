"""Builders for engine test data: each test states only what differs from a sensible default."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.engine.types import OfferFacts, PricingContext, ProductFacts

NOW = datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc)  # 09:00 PKT


def product(**overrides) -> ProductFacts:
    values = dict(id=14, name="Surf Excel 1kg", category="detergent", list_price=Decimal("640.00"),
                  floor=Decimal("544.00"), stock=500, active=True)
    values.update(overrides)
    return ProductFacts(**values)


def offer(**overrides) -> OfferFacts:
    values = dict(id=7, name="4% off Surf Excel", product_id=14, category=None, discount_type="percent",
                  discount_value=Decimal("4"), min_qty=1, segment=None, starts_at=NOW - timedelta(days=7),
                  ends_at=None, stackable=False, active=True)
    values.update(overrides)
    return OfferFacts(**values)


def ctx(segment: str | None = "regular", now: datetime = NOW) -> PricingContext:
    return PricingContext(segment=segment, now=now)
