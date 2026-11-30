"""The engine's database side. The only engine module that imports SQLAlchemy.

`SqlEngineStore` reads in a short session of its own and hands back plain
dataclasses, so no connection stays checked out while the explanation is
written. `SqlTraceSink` writes into the caller's session and never commits,
so the trace and the caller's own changes are saved together or not at all.
"""
import logging
import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from datetime import datetime, timezone

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app import models
from app.contracts import DecisionTrace
from app.engine.types import EngineFacts, OfferFacts, ProductFacts

log = logging.getLogger("orderwise.engine")

SessionFactory = Callable[[], AbstractContextManager[Session]]


def _aware(value: datetime) -> datetime:
    """Postgres returns timezone-aware values; SQLite (tests) returns naive UTC."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _product(row: models.Product) -> ProductFacts:
    return ProductFacts(id=row.id, name=row.name, category=row.category, list_price=row.unit_price,
                        floor=row.price_floor, stock=row.stock_level, active=row.active)


def _offer(row: models.Offer) -> OfferFacts | None:
    try:
        return OfferFacts(id=row.id, name=row.name, product_id=row.product_id, category=row.category,
                          discount_type=row.discount_type, discount_value=row.discount_value, min_qty=row.min_qty,
                          segment=row.retailer_segment, starts_at=_aware(row.starts_at),
                          ends_at=_aware(row.ends_at) if row.ends_at else None,
                          stackable=row.stackable, active=row.active)
    except ValueError:
        # Bad data must not take the engine down: skip the offer and leave a trail.
        log.warning("skipping invalid offer %s", row.id, exc_info=True)
        return None


class SqlEngineStore:
    def __init__(self, sessions: SessionFactory):
        self._sessions = sessions

    def pricing_facts(self, product_ids: Sequence[int], segment: str | None, at: datetime) -> EngineFacts:
        ids = sorted(set(product_ids))
        if not ids:
            return EngineFacts()
        at = at.astimezone(timezone.utc)
        with self._sessions() as session:
            products = {row.id: _product(row)
                        for row in session.scalars(select(models.Product).where(models.Product.id.in_(ids)))}
            if not products:
                return EngineFacts()
            categories = sorted({p.category for p in products.values() if p.category})
            Offer = models.Offer
            # Only offers that could apply to this basket, this retailer and this moment.
            # Pricing checks every condition again, so a broader list is safe, never wrong.
            query = (select(Offer)
                     .where(Offer.active.is_(True), Offer.starts_at <= at,
                            or_(Offer.ends_at.is_(None), Offer.ends_at > at),
                            or_(Offer.retailer_segment.is_(None), Offer.retailer_segment == segment),
                            or_(Offer.product_id.in_(list(products)),
                                and_(Offer.product_id.is_(None), Offer.category.in_(categories)),
                                and_(Offer.product_id.is_(None), Offer.category.is_(None))))
                     .order_by(Offer.id))
            offers = tuple(o for o in map(_offer, session.scalars(query)) if o is not None)
        return EngineFacts(products=products, offers=offers)


class SqlTraceSink:
    def __init__(self, db: Session):
        self._db = db

    def save(self, trace: DecisionTrace) -> uuid.UUID:
        row = models.DecisionTrace(
            id=trace.id or uuid.uuid4(), kind=trace.kind.value, action=trace.action, retailer_id=trace.retailer_id,
            inputs=trace.inputs, rules_fired=list(trace.rules_fired), outcome=trace.outcome,
            explanation=trace.explanation, model=trace.model, prompt_version=trace.prompt_version,
            latency_ms=trace.latency_ms)
        self._db.add(row)
        self._db.flush()  # constraint errors surface here, inside the caller's transaction
        return row.id
