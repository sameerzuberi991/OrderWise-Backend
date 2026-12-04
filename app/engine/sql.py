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
from datetime import date, datetime, timezone

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models
from app.contracts import DecisionTrace
from app.engine.types import EngineFacts, OfferFacts, OrderLine, ProductFacts

log = logging.getLogger("orderwise.engine")

SessionFactory = Callable[[], AbstractContextManager[Session]]


def _aware(value: datetime) -> datetime:
    """Postgres returns timezone-aware values; SQLite (tests) returns naive UTC."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _product(row: models.Product) -> ProductFacts:
    return ProductFacts(id=row.id, name=row.name, category=row.category, list_price=row.unit_price,
                        floor=row.price_floor, stock=row.stock_level, active=row.active,
                        expiry_date=row.expiry_date)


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


def _live_offers(segment: str | None, at: datetime) -> Select:
    """Offers that are switched on, inside their dates and open to this segment.
    Pricing checks every condition again, so a broader list is safe, never wrong."""
    Offer = models.Offer
    return (select(Offer)
            .where(Offer.active.is_(True), Offer.starts_at <= at,
                   or_(Offer.ends_at.is_(None), Offer.ends_at > at),
                   or_(Offer.retailer_segment.is_(None), Offer.retailer_segment == segment))
            .order_by(Offer.id))


class SqlEngineStore:
    def __init__(self, sessions: SessionFactory):
        self._sessions = sessions

    def pricing_facts(self, product_ids: Sequence[int], segment: str | None, at: datetime) -> EngineFacts:
        ids = sorted(set(product_ids))
        if not ids:
            return EngineFacts()
        at = at.astimezone(timezone.utc)
        Offer = models.Offer
        with self._sessions() as session:
            products = {row.id: _product(row)
                        for row in session.scalars(select(models.Product).where(models.Product.id.in_(ids)))}
            if not products:
                return EngineFacts()
            categories = sorted({p.category for p in products.values() if p.category})
            # Narrowed to offers that target something in this basket.
            query = _live_offers(segment, at).where(or_(
                Offer.product_id.in_(list(products)),
                and_(Offer.product_id.is_(None), Offer.category.in_(categories)),
                and_(Offer.product_id.is_(None), Offer.category.is_(None))))
            offers = tuple(o for o in map(_offer, session.scalars(query)) if o is not None)
        return EngineFacts(products=products, offers=offers)

    def offer_catalogue(self, segment: str | None, at: datetime) -> EngineFacts:
        at = at.astimezone(timezone.utc)
        Product = models.Product
        with self._sessions() as session:
            offers = tuple(o for o in map(_offer, session.scalars(_live_offers(segment, at))) if o is not None)
            if not offers:
                return EngineFacts()
            query = select(Product).where(Product.active.is_(True))
            if not any(o.product_id is None and o.category is None for o in offers):  # no offer on everything
                ids = [o.product_id for o in offers if o.product_id is not None]
                categories = sorted({o.category for o in offers if o.product_id is None and o.category})
                query = query.where(or_(Product.id.in_(ids), Product.category.in_(categories)))
            products = {row.id: _product(row) for row in session.scalars(query.order_by(Product.id))}
        return EngineFacts(products=products, offers=offers)

    def order_history(self, retailer_id: int, since: datetime) -> list[OrderLine]:
        Order, OrderItem = models.Order, models.OrderItem
        query = (select(Order.id, OrderItem.product_id, Order.created_at, OrderItem.quantity)
                 .join(OrderItem, OrderItem.order_id == Order.id)
                 .where(Order.retailer_id == retailer_id, Order.created_at >= since.astimezone(timezone.utc))
                 .order_by(Order.created_at, Order.id))
        with self._sessions() as session:
            rows = session.execute(query).all()
        return [OrderLine(order_id=order_id, product_id=product_id, ordered_at=_aware(at), qty=qty)
                for order_id, product_id, at, qty in rows]

    def reminded_dues(self, retailer_id: int, since: date) -> set[tuple[int, date]]:
        Reminder = models.Reminder
        query = (select(Reminder.product_id, Reminder.due_on)
                 .where(Reminder.retailer_id == retailer_id, Reminder.due_on >= since))
        with self._sessions() as session:
            return {(product_id, due_on) for product_id, due_on in session.execute(query)}


class SqlTraceSink:
    def __init__(self, db: Session):
        self._db = db

    @staticmethod
    def _row(trace: DecisionTrace) -> models.DecisionTrace:
        return models.DecisionTrace(
            id=trace.id or uuid.uuid4(), kind=trace.kind.value, action=trace.action, retailer_id=trace.retailer_id,
            inputs=trace.inputs, rules_fired=list(trace.rules_fired), outcome=trace.outcome,
            explanation=trace.explanation, model=trace.model, prompt_version=trace.prompt_version,
            latency_ms=trace.latency_ms)

    def save(self, trace: DecisionTrace) -> uuid.UUID:
        row = self._row(trace)
        self._db.add(row)
        self._db.flush()  # constraint errors surface here, inside the caller's transaction
        return row.id

    def get(self, trace_id: uuid.UUID) -> DecisionTrace | None:
        row = self._db.get(models.DecisionTrace, trace_id)
        return DecisionTrace.model_validate(row) if row is not None else None

    def save_once(self, trace: DecisionTrace) -> uuid.UUID:
        if trace.id is None:
            raise ValueError("save_once needs a trace with a deterministic id")
        try:
            # A savepoint, so losing a race to a concurrent request undoes only this insert.
            with self._db.begin_nested():
                self._db.add(self._row(trace))
        except IntegrityError:
            log.info("trace %s was saved concurrently; keeping the existing one", trace.id)
        return trace.id
