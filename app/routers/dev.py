"""Development-only helpers. Not mounted when ENV=production."""
from datetime import date, datetime, time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.contracts import Decision, Intent
from app.db import get_db
from app.deps import require_role
from app.engine import Engine, EngineError, get_engine
from app.engine.ports import PKT
from app.engine.reminders import ReminderRunSummary, run_reminders
from app.identity import retailer_context
from app.models import Retailer
from app.messaging.service import simulate
from app.messaging.types import SimulateResult

router = APIRouter(prefix="/dev", tags=["dev"], dependencies=[Depends(require_role("distributor"))])


class DecideRequest(BaseModel):
    retailer_id: int
    intent: Intent


@router.post("/decide", response_model=Decision)
def try_decide(body: DecideRequest, db: Session = Depends(get_db), engine: Engine = Depends(get_engine)):
    """Run an Intent through the engine by hand. Saves the decision trace."""
    retailer = db.get(Retailer, body.retailer_id)
    if retailer is None:
        raise HTTPException(404, "No such retailer")
    try:
        decision = engine.decide(body.intent, retailer_context(retailer, db))
    except EngineError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return decision


class RunRemindersRequest(BaseModel):
    retailer_id: Optional[int] = None  # default: every opted-in retailer
    as_of: Optional[date] = None       # pretend it is 09:00 PKT on this day (demo: make a reminder due)


@router.post("/run-reminders", response_model=ReminderRunSummary)
def run_reminders_now(body: RunRemindersRequest):
    """Run the daily reminder job now, as the 09:00 schedule would."""
    if body.as_of is None:
        return run_reminders(retailer_id=body.retailer_id)
    pretend = datetime.combine(body.as_of, time(9, 0), tzinfo=PKT)
    return run_reminders(retailer_id=body.retailer_id, clock=lambda: pretend)


class SimulateRequest(BaseModel):
    phone: str = Field(min_length=1, description="The retailer's number, any format: 923001234567, 0300-1234567")
    text: str = Field(min_length=1, max_length=1000, description="The message, as the retailer would type it in the chat")


@router.post("/simulate", response_model=SimulateResult)
def simulate_message(body: SimulateRequest, db: Session = Depends(get_db),
                     user=Depends(require_role("distributor"))):
    """Unaiza: type a retailer's chat message and see the agent's replies and what it
    understood. Same path as a real message to this distributor (same conversation, same
    orders); nothing is written into the retailer's chat. The demo backup."""
    return simulate(db, body.phone, body.text, distributor_id=user.id)


# ---------------------------------------------------------------- demo login (TEMPORARY)
# One-click sign-in as the two seeded demo accounts, so the team can look at the
# seed data without typing the PIN. Mounted only when ENV=development and
# DEMO_LOGIN is on (app/main.py); never in production. Remove before release.
from typing import Literal  # noqa: E402

from sqlalchemy import select  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.identity import normalise_phone  # noqa: E402
from app.models import User  # noqa: E402
from app.routers.auth import LoginResponse  # noqa: E402
from app.security import create_access_token  # noqa: E402

demo_router = APIRouter(prefix="/dev", tags=["dev"])


class DemoLoginRequest(BaseModel):
    role: Literal["retailer", "distributor"]


@demo_router.post("/demo-login", response_model=LoginResponse)
def demo_login(body: DemoLoginRequest, db: Session = Depends(get_db)):
    """Sign in as the seeded demo retailer (DEMO_PHONE) or the seeded distributor."""
    from app.seed import DISTRIBUTOR_PHONE
    phone = DISTRIBUTOR_PHONE if body.role == "distributor" else normalise_phone(get_settings().demo_phone)
    user = db.scalar(select(User).where(User.phone == phone, User.role == body.role, User.active.is_(True)))
    if user is None:
        raise HTTPException(404, "Demo account not found. Run `python -m app.seed` first.")
    return LoginResponse(access_token=create_access_token(user.id, user.role), user=user)
