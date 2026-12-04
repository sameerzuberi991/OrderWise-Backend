"""Retailer profiles. Also the worked example of the two access rules:
a retailer sees only their own record; the distributor sees all of them."""
from datetime import datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import current_retailer_id, require_role
from app.contracts import Money
from app.identity import khata_balance
from app.models import KhataEntry, Retailer

router = APIRouter(prefix="/retailers", tags=["retailers"])


class RetailerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    phone: str
    area: str
    segment: Optional[str]


@router.get("/me", response_model=RetailerOut)
def my_profile(retailer_id: int = Depends(current_retailer_id), db: Session = Depends(get_db)):
    return db.get(Retailer, retailer_id)


class RetailerAccountOut(RetailerOut):
    balance: Money   # khata: positive = the shop owes the distributor


@router.get("", response_model=list[RetailerAccountOut], dependencies=[Depends(require_role("distributor"))])
def list_retailers(db: Session = Depends(get_db)):
    """Every shop with its khata balance, for the distributor's Retailers page."""
    signed = case((KhataEntry.entry_type == "credit", -KhataEntry.amount), else_=KhataEntry.amount)
    balances = dict(db.execute(select(KhataEntry.retailer_id, func.coalesce(func.sum(signed), 0))
                               .group_by(KhataEntry.retailer_id)).all())
    return [RetailerAccountOut(id=r.id, name=r.name, phone=r.phone, area=r.area, segment=r.segment,
                               balance=balances.get(r.id, Decimal(0)))
            for r in db.scalars(select(Retailer).order_by(Retailer.name))]


class PaymentIn(BaseModel):
    amount: Decimal = Field(gt=0, le=100_000_000)
    note: Optional[str] = Field(default=None, max_length=200)


class KhataEntryOut(BaseModel):
    id: int
    retailer_id: int
    entry_type: str
    amount: Money
    note: Optional[str]
    created_at: datetime
    balance: Money  # the retailer's balance after this payment


@router.post("/{retailer_id}/payments", response_model=KhataEntryOut, status_code=201,
             dependencies=[Depends(require_role("distributor"))])
def record_payment(retailer_id: int, body: PaymentIn, db: Session = Depends(get_db)):
    """Record a payment the distributor received (a khata credit). OrderWise does not move money."""
    if db.get(Retailer, retailer_id) is None:
        raise HTTPException(404, "Retailer not found.")
    entry = KhataEntry(retailer_id=retailer_id, entry_type="credit", amount=body.amount.quantize(Decimal("0.01")),
                       note=(body.note or "").strip() or "Payment received")
    db.add(entry)
    db.commit()
    return KhataEntryOut(id=entry.id, retailer_id=retailer_id, entry_type=entry.entry_type, amount=entry.amount,
                         note=entry.note, created_at=entry.created_at, balance=khata_balance(db, retailer_id))
