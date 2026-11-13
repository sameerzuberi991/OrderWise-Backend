"""Retailer profiles. Also the worked example of the two access rules:
a retailer sees only their own record; the distributor sees all of them."""
from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import current_retailer_id, require_role
from app.models import Retailer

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


@router.get("", response_model=list[RetailerOut], dependencies=[Depends(require_role("distributor"))])
def list_retailers(db: Session = Depends(get_db)):
    return db.scalars(select(Retailer).order_by(Retailer.name)).all()
