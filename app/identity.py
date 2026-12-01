"""Who is this phone number? One rule for every login (the web app and its chat):
`retailers.phone` is the identity, stored as digits with the country code."""
import re
from typing import Optional

from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.contracts import RetailerContext
from app.models import KhataEntry, Retailer

DEFAULT_COUNTRY_CODE = "92"


def normalise_phone(raw: str) -> str:
    """'+92 300 1234567', '0300-1234567', '923001234567@s.whatsapp.net' -> '923001234567'."""
    digits = re.sub(r"\D", "", str(raw).split("@")[0])
    if digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0"):
        digits = DEFAULT_COUNTRY_CODE + digits[1:]
    return digits


def retailer_for_phone(db: Session, phone: str) -> Optional[Retailer]:
    return db.scalar(select(Retailer).where(Retailer.phone == normalise_phone(phone)))


def khata_balance(db: Session, retailer_id: int) -> Decimal:
    """What the retailer owes: debits and adjustments minus credits (same rule as the
    khata_balances view; computed here so it also works on the test database)."""
    signed = case((KhataEntry.entry_type == "credit", -KhataEntry.amount), else_=KhataEntry.amount)
    total = db.scalar(select(func.coalesce(func.sum(signed), 0)).where(KhataEntry.retailer_id == retailer_id))
    return Decimal(total or 0).quantize(Decimal("0.01"))


def retailer_context(retailer: Retailer, db: Session) -> RetailerContext:
    """The context handed to `decide`, including the current khata balance."""
    return RetailerContext(retailer_id=retailer.id, phone=retailer.phone, name=retailer.name,
                           area=retailer.area, segment=retailer.segment,
                           khata_balance=khata_balance(db, retailer.id))
