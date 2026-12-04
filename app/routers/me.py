"""The logged-in retailer's own data. Every query is scoped by current_retailer_id,
never by an id taken from the request."""
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts import Intent, IntentItem, IntentType, Language, Money
from app.db import get_db
from app.deps import current_retailer_id
from app.engine import build_engine
from app.engine.insights import OfferView, ReorderSuggestion, offers_for, reorder_suggestions
from app.identity import retailer_context
from app.models import KhataEntry, Order, Retailer
from app.services.orders import line_price, load_orders, order_total, place_order

router = APIRouter(prefix="/me", tags=["retailer"])

HISTORY_LIMIT = 50
STATEMENT_LIMIT = 100


class OrderItemOut(BaseModel):
    product_id: int
    name: str
    quantity: int
    unit_price: Money
    line_total: Money


class OrderOut(BaseModel):
    id: int
    status: str
    source: str
    created_at: datetime
    items: list[OrderItemOut]
    total: Money


class AddedLine(BaseModel):
    product_id: int
    name: str
    quantity: int
    requested: int
    unit_price: Money


class SkippedLine(BaseModel):
    product_id: int
    name: str
    reason: str


class ReorderOut(BaseModel):
    order: OrderOut
    added: list[AddedLine]
    skipped: list[SkippedLine]


class KhataLine(BaseModel):
    id: int
    created_at: datetime
    entry_type: str
    amount: Money        # signed: positive adds to what you owe, negative reduces it
    note: Optional[str]
    order_id: Optional[int]
    balance_after: Money


class KhataOut(BaseModel):
    balance: Money       # positive = you owe the distributor
    entries: list[KhataLine]  # newest first


def order_out(order: Order) -> OrderOut:
    return OrderOut(
        id=order.id, status=order.status, source=order.source, created_at=order.created_at,
        items=[OrderItemOut(product_id=i.product_id, name=i.product.name, quantity=i.quantity,
                            unit_price=line_price(i), line_total=line_price(i) * i.quantity) for i in order.items],
        total=order_total(order))


def signed(entry: KhataEntry) -> Decimal:
    return -entry.amount if entry.entry_type == "credit" else entry.amount


def _context(db: Session, retailer_id: int):
    return retailer_context(db.get(Retailer, retailer_id), db)


@router.get("/orders", response_model=list[OrderOut])
def my_orders(retailer_id: int = Depends(current_retailer_id), db: Session = Depends(get_db)):
    """Order history with live status, newest first."""
    return [order_out(o) for o in load_orders(db, retailer_id=retailer_id, limit=HISTORY_LIMIT)]


@router.post("/orders/{order_id}/reorder", response_model=ReorderOut, status_code=201)
def reorder(order_id: int, retailer_id: int = Depends(current_retailer_id), db: Session = Depends(get_db)):
    """One-tap reorder: place a new pending order with the same items, capped at what is in stock."""
    past = next(iter(load_orders(db, retailer_id=retailer_id, order_id=order_id)), None)
    if past is None:
        raise HTTPException(404, "Order not found.")
    return _place_priced(db, retailer_id, [(i.product_id, i.quantity) for i in past.items])


@router.get("/khata", response_model=KhataOut)
def my_khata(since: Optional[date] = None, retailer_id: int = Depends(current_retailer_id),
             db: Session = Depends(get_db)):
    """Balance and statement of dues. The balance is derived from every entry; `since`
    (YYYY-MM-DD) limits the statement lines, not the balance."""
    entries = db.scalars(select(KhataEntry).where(KhataEntry.retailer_id == retailer_id)
                         .order_by(KhataEntry.created_at, KhataEntry.id)).all()
    running, lines = Decimal(0), []
    for e in entries:
        running += signed(e)
        lines.append(KhataLine(id=e.id, created_at=e.created_at, entry_type=e.entry_type, amount=signed(e),
                               note=e.note, order_id=e.order_id, balance_after=running))
    if since is not None:
        lines = [l for l in lines if _day(l.created_at) >= since]
    return KhataOut(balance=running, entries=lines[::-1][:STATEMENT_LIMIT])


def _day(ts: datetime) -> date:
    return (ts.astimezone(timezone.utc) if ts.tzinfo else ts).date()


@router.get("/offers", response_model=list[OfferView])
def my_offers(retailer_id: int = Depends(current_retailer_id), db: Session = Depends(get_db)):
    """Active offers that apply to this retailer, each with why it applies."""
    return offers_for(db, _context(db, retailer_id))


@router.get("/reorder-suggestions", response_model=list[ReorderSuggestion])
def my_reorder_suggestions(retailer_id: int = Depends(current_retailer_id), db: Session = Depends(get_db)):
    """What to order again, each with the reason. Saves each new suggestion's decision trace."""
    suggestions = reorder_suggestions(db, _context(db, retailer_id))
    db.commit()
    return suggestions


class WantedLine(BaseModel):
    product_id: int
    quantity: int = Field(gt=0, le=10_000)


class NewOrderIn(BaseModel):
    items: list[WantedLine] = Field(min_length=1, max_length=100)


@router.post("/orders", response_model=ReorderOut, status_code=201)
def place_new_order(body: NewOrderIn, retailer_id: int = Depends(current_retailer_id),
                           db: Session = Depends(get_db)):
    """Place an order from chosen products (e.g. the reorder suggestions), capped at stock."""
    return _place_priced(db, retailer_id, [(i.product_id, i.quantity) for i in body.items])


def _place_priced(db: Session, retailer_id: int, wanted: list[tuple[int, int]]) -> ReorderOut:
    """A web order priced by the engine exactly as the chat prices it: offers applied,
    never below the floor, linked to the decision's trace (G7). Committed."""
    intent = Intent(type=IntentType.order, language=Language.en, raw_text="[web order]",
                    items=[IntentItem(product_id=pid, qty=Decimal(qty), unit="piece") for pid, qty in wanted])
    decision = build_engine(db).decide(intent, _context(db, retailer_id))
    prices = {item.product_id: item.net_unit_price for item in decision.items}
    order, added, skipped = place_order(db, retailer_id, wanted, trace_id=uuid.UUID(decision.trace_id),
                                        prices=prices)
    if order is None:
        db.commit()   # keep the decision trace: it records why nothing could be ordered
        raise HTTPException(409, "None of these items can be ordered right now: "
                                 + ", ".join(f"{s['name']} ({s['reason']})" for s in skipped) + ".")
    db.commit()
    fresh = load_orders(db, retailer_id=retailer_id, order_id=order.id)[0]
    return ReorderOut(order=order_out(fresh), added=added, skipped=skipped)
