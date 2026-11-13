from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import get_current_user
from app.identity import normalise_phone
from app.models import User
from app.security import create_access_token, hash_pin, verify_pin

router = APIRouter(prefix="/auth", tags=["auth"])

# Checked when the phone is unknown, so both failures take about the same time.
_DUMMY_HASH = hash_pin("not-a-real-pin")


class LoginRequest(BaseModel):
    phone: str
    pin: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    phone: str
    role: Literal["retailer", "distributor"]
    retailer_id: Optional[int]
    name: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    user: UserOut


@router.post("/login", response_model=LoginResponse)
def login(body: LoginRequest, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.phone == normalise_phone(body.phone)))
    ok = verify_pin(body.pin, user.pin_hash if user else _DUMMY_HASH)
    if user is None or not user.active or not ok:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong phone number or PIN")
    return LoginResponse(access_token=create_access_token(user.id, user.role), user=user)


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user
