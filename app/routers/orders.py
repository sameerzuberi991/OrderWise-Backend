"""Distributor order desk (ported from the Node prototype's routes/orders.js)."""
from datetime import date
from uuid import UUID
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.contracts import Money
from app.db import get_db
from app.deps import require_role
from app.models import Order, OrderItem, Product
from app.services.orders import fulfil, load_orders, order_total

router = APIRouter(prefix="/orders", tags=["distributor"], dependencies=[Depends(require_role("distributor"))])


class OrderLineOut(BaseModel):
    name: str
    quantity: int


class DeskOrderOut(BaseModel):
    id: int
    status: str
    source: str
    created_at: str
    retailer: str
    area: str
    items: list[OrderLineOut]
    total: Money
    trace_id: Optional[UUID] = None  # the engine decision that priced it (GET /dev/traces/{id})


class StockOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    stock_level: int
    expiry_flag: bool
    expiry_date: Optional[date]


class FulfilOut(BaseModel):
    id: int
    status: str


def _desk_order(o: Order) -> DeskOrderOut:
    return DeskOrderOut(id=o.id, status=o.status, source=o.source, created_at=o.created_at.isoformat(),
                        retailer=o.retailer.name, area=o.retailer.area,
                        items=[OrderLineOut(name=i.product.name, quantity=i.quantity) for i in o.items],
                        total=order_total(o), trace_id=o.trace_id)


@router.get("", response_model=list[DeskOrderOut])
def list_orders(status: Optional[Literal["pending", "fulfilled"]] = None, db: Session = Depends(get_db)):
    """Latest 60 orders across all retailers, optionally only pending or only fulfilled."""
    return [_desk_order(o) for o in load_orders(db, status=status, limit=60)]


@router.get("/products", response_model=list[StockOut])
def stock_levels(db: Session = Depends(get_db)):
    """Stock sidebar: active products, lowest stock first."""
    return db.scalars(select(Product).where(Product.active.is_(True))
                      .order_by(Product.stock_level, Product.name)).all()


@router.post("/{order_id}/fulfill", response_model=FulfilOut)
def fulfil_order(order_id: int, db: Session = Depends(get_db)):
    """Mark delivered: stock goes down and the retailer's khata is charged."""
    order = db.scalar(select(Order).where(Order.id == order_id)
                      .options(selectinload(Order.items).selectinload(OrderItem.product)).with_for_update())
    if order is None:
        raise HTTPException(404, "Order not found.")
    if order.status == "fulfilled":
        raise HTTPException(409, "This order is already fulfilled.")
    fulfil(db, order)
    db.commit()
    return FulfilOut(id=order.id, status=order.status)
