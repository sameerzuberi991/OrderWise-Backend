"""Distributor demand overview (ported from the Node prototype's routes/analytics.js).
The Brand-only by-area report is out of scope and was not ported."""
from collections import Counter
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.contracts import Money
from app.db import get_db
from app.deps import require_role
from app.services.orders import load_orders, order_total

router = APIRouter(prefix="/analytics", tags=["distributor"], dependencies=[Depends(require_role("distributor"))])


class SummaryOut(BaseModel):
    orders_this_week: int = Field(serialization_alias="ordersThisWeek")
    value_this_week: Money = Field(serialization_alias="valueThisWeek")
    active_retailers: int = Field(serialization_alias="activeRetailers")


class DayOut(BaseModel):
    day: date
    orders: int


class TopProductOut(BaseModel):
    name: str
    quantity: int


def _since(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


@router.get("/summary", response_model=SummaryOut, response_model_by_alias=True)
def summary(db: Session = Depends(get_db)):
    week = load_orders(db, since=_since(7))
    return SummaryOut(orders_this_week=len(week), value_this_week=sum((order_total(o) for o in week), 0),
                      active_retailers=len({o.retailer_id for o in week}))


@router.get("/orders-per-day", response_model=list[DayOut])
def orders_per_day(db: Session = Depends(get_db)):
    """Last 14 days (UTC), zero-filled."""
    today = datetime.now(timezone.utc).date()
    counts = Counter(o.created_at.astimezone(timezone.utc).date() if o.created_at.tzinfo else o.created_at.date()
                     for o in load_orders(db, since=_since(14)))
    return [DayOut(day=d, orders=counts.get(d, 0)) for d in (today - timedelta(days=n) for n in range(13, -1, -1))]


@router.get("/top-products", response_model=list[TopProductOut])
def top_products(db: Session = Depends(get_db)):
    """Top 5 products by quantity ordered over the last 6 weeks."""
    qty: Counter[str] = Counter()
    for o in load_orders(db, since=_since(42)):
        for i in o.items:
            qty[i.product.name] += i.quantity
    return [TopProductOut(name=n, quantity=q) for n, q in qty.most_common(5)]
