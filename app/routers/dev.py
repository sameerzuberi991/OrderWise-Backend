"""Development-only helpers. Not mounted when ENV=production."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.contracts import Decision, Intent
from app.db import get_db
from app.deps import require_role
from app.engine import decide
from app.identity import retailer_context
from app.models import Retailer

router = APIRouter(prefix="/dev", tags=["dev"], dependencies=[Depends(require_role("distributor"))])


class DecideRequest(BaseModel):
    retailer_id: int
    intent: Intent


@router.post("/decide", response_model=Decision)
def try_decide(body: DecideRequest, db: Session = Depends(get_db)):
    """Run an Intent through the engine by hand (fake engine until Faizan's lands)."""
    retailer = db.get(Retailer, body.retailer_id)
    if retailer is None:
        raise HTTPException(404, "No such retailer")
    return decide(body.intent, retailer_context(retailer))
