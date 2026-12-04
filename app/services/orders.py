"""Order helpers shared by the distributor and retailer endpoints."""
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.engine.ports import PKT
from app.models import KhataEntry, Order, OrderItem, Product

ZERO = Decimal("0")


def line_price(item: OrderItem) -> Decimal:
    """Price charged for one unit: the price at order time, else today's list price."""
    return item.unit_price if item.unit_price is not None else item.product.unit_price


def order_total(order: Order) -> Decimal:
    return sum((line_price(i) * i.quantity for i in order.items), ZERO)


def load_orders(db: Session, *, retailer_id: int | None = None, order_id: int | None = None,
                status: str | None = None, since: datetime | None = None, limit: int | None = None) -> Sequence[Order]:
    """Orders newest first, with retailer, items and products loaded in a few queries."""
    q = (select(Order)
         .options(selectinload(Order.items).selectinload(OrderItem.product), selectinload(Order.retailer))
         .order_by(Order.created_at.desc(), Order.id.desc()))
    if retailer_id is not None:
        q = q.where(Order.retailer_id == retailer_id)
    if order_id is not None:
        q = q.where(Order.id == order_id)
    if status is not None:
        q = q.where(Order.status == status)
    if since is not None:
        q = q.where(Order.created_at >= since)
    if limit is not None:
        q = q.limit(limit)
    return db.scalars(q).all()


def fulfil(db: Session, order: Order) -> None:
    """Mark delivered: take the goods out of stock and charge the retailer's khata.
    The caller commits."""
    order.status = "fulfilled"
    total = ZERO
    for item in order.items:
        item.product.stock_level = max(0, item.product.stock_level - item.quantity)
        total += line_price(item) * item.quantity
    if total > 0:
        db.add(KhataEntry(retailer_id=order.retailer_id, entry_type="debit", amount=total,
                          order_id=order.id, note=f"Order #{order.id} delivered"))


def is_expired(product: Product, today: date | None = None) -> bool:
    """Past its due date (a Pakistan date): never sold."""
    today = today or datetime.now(PKT).date()
    return product.expiry_date is not None and product.expiry_date < today


def place_order(db: Session, retailer_id: int, wanted: list[tuple[int, int]], *, source: str = "web",
                trace_id: uuid.UUID | None = None, prices: Mapping[int, Decimal] | None = None
                ) -> tuple[Order | None, list[dict], list[dict]]:
    """Create a pending order from (product_id, quantity) pairs, capped at what is in stock.
    `source` is whatsapp (the chat, still so named; G8) or web; `trace_id` is the engine decision that priced it, if any.
    `prices` are the engine's net prices per piece (after offers, never below the floor);
    each line stores its net price, or today's list price for a product the engine did
    not price (G7). Expired products are left out. Returns (order or None, added lines,
    skipped lines). The caller commits."""
    merged: dict[int, int] = {}
    for pid, qty in wanted:  # the same product twice becomes one line
        merged[pid] = merged.get(pid, 0) + qty
    wanted = list(merged.items())
    ids = list(merged)
    products = {p.id: p for p in db.scalars(select(Product).where(Product.id.in_(ids))).all()}

    added, skipped, lines = [], [], []
    for pid, qty in wanted:
        product = products.get(pid)
        if product is None or not product.active:
            skipped.append({"product_id": pid, "name": product.name if product else f"Product {pid}",
                            "reason": "no longer sold"})
            continue
        if is_expired(product):
            skipped.append({"product_id": pid, "name": product.name, "reason": "expired"})
            continue
        if product.stock_level <= 0:
            skipped.append({"product_id": pid, "name": product.name, "reason": "out of stock"})
            continue
        granted = min(qty, product.stock_level)
        price = (prices or {}).get(pid, product.unit_price)
        lines.append(OrderItem(product_id=pid, quantity=granted, unit_price=price))
        added.append({"product_id": pid, "name": product.name, "quantity": granted,
                      "requested": qty, "unit_price": price})

    if not lines:
        return None, added, skipped
    order = Order(retailer_id=retailer_id, status="pending", source=source, trace_id=trace_id, items=lines)
    db.add(order)
    db.flush()
    return order, added, skipped
