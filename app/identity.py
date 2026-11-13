"""Who is this phone number? One rule for WhatsApp and the web app:
`retailers.phone` is the identity, stored as digits with the country code."""
import re
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts import RetailerContext
from app.models import Retailer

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


def retailer_context(retailer: Retailer) -> RetailerContext:
    """The context handed to `decide`. Khata balance is added by Sameer's ledger later."""
    return RetailerContext(retailer_id=retailer.id, phone=retailer.phone, name=retailer.name,
                           area=retailer.area, segment=retailer.segment)
