"""Login and sign-up.

Sign-up takes three calls: POST /auth/signup emails a 6-digit code, POST
/auth/signup/verify checks it, creates the account and logs it in, and POST
/auth/signup/resend sends a new code. Nothing is created until the code is confirmed.
"""
import hmac
import math
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import mailer
from app.config import get_settings
from app.db import get_db
from app.deps import get_current_user
from app.identity import normalise_phone
from app.models import PendingSignup, Retailer, User
from app.security import create_access_token, hash_pin, verify_pin

router = APIRouter(prefix="/auth", tags=["auth"])

# Checked when the phone is unknown, so both failures take about the same time.
_DUMMY_HASH = hash_pin("not-a-real-pin")

CODE_TTL = timedelta(minutes=10)    # how long an emailed code works
RESEND_AFTER = timedelta(seconds=60)  # the shortest gap between two codes
MAX_CODE_ATTEMPTS = 5               # wrong codes allowed before a new one must be sent
MIN_PASSWORD = 8
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class LoginRequest(BaseModel):
    phone: str
    pin: str  # the PIN of a seeded login, or the password of a signed-up one


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    phone: str
    role: Literal["retailer", "distributor"]
    retailer_id: Optional[int]
    name: str
    email: Optional[str] = None


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    user: UserOut


@router.post("/login", response_model=LoginResponse)
def login(body: LoginRequest, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.phone == normalise_phone(body.phone)))
    ok = verify_pin(body.pin, user.pin_hash if user else _DUMMY_HASH)
    if user is None or not user.active or not ok:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong phone number or password")
    return LoginResponse(access_token=create_access_token(user.id, user.role), user=user)


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user


# ---------------------------------------------------------------- sign-up
class SignupRequest(BaseModel):
    role: Literal["retailer", "distributor"]
    name: str
    email: str
    phone: str
    password: str
    signup_code: Optional[str] = None  # distributors only: DISTRIBUTOR_SIGNUP_CODE


class SignupStarted(BaseModel):
    signup_id: uuid.UUID          # send it back with the code
    email: str                    # where the code went
    expires_in_seconds: int
    resend_after_seconds: int


class VerifySignupRequest(BaseModel):
    signup_id: uuid.UUID
    code: str


class ResendCodeRequest(BaseModel):
    signup_id: uuid.UUID


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(moment: datetime) -> datetime:
    """SQLite gives back naive datetimes; they were stored as UTC."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def _invalid(message: str) -> HTTPException:
    return HTTPException(422, message)


def _clean(body: SignupRequest) -> tuple[str, str, str]:
    """The name, email and phone as stored, or a 422 with a message to show."""
    name = " ".join(body.name.split())
    if not name or len(name) > 100:
        raise _invalid("Enter your name (up to 100 characters).")
    email = body.email.strip().lower()
    if len(email) > 254 or not _EMAIL.match(email):
        raise _invalid("Enter a valid email address.")
    phone = normalise_phone(body.phone)
    if not 11 <= len(phone) <= 15:
        raise _invalid("Enter the full mobile number, e.g. 0300 1234567.")
    if not MIN_PASSWORD <= len(body.password) <= 128:
        raise _invalid(f"Choose a password of at least {MIN_PASSWORD} characters.")
    return name, email, phone


def _check_distributor_code(given: Optional[str]) -> None:
    expected = get_settings().distributor_signup_code
    if not expected:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Distributor sign-up is closed. Ask the OrderWise team for an account.")
    if not hmac.compare_digest((given or "").strip().encode(), expected.encode()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "That distributor sign-up code is not right.")


def _check_free(db: Session, email: str, phone: str) -> None:
    """409 if the email or the phone number already belongs to an account or a shop."""
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists. Sign in instead.")
    taken = (db.scalar(select(User.id).where(User.phone == phone)) is not None
             or db.scalar(select(Retailer.id).where(Retailer.phone == phone)) is not None)
    if taken:
        raise HTTPException(status.HTTP_409_CONFLICT, "This mobile number already has an account. Sign in instead.")


def _email_code(pending: PendingSignup, code: str) -> None:
    minutes = int(CODE_TTL.total_seconds() // 60)
    body = (f"Hi {pending.name},\n\n"
            f"Your OrderWise sign-up code is {code}\n\n"
            f"Enter it on the sign-up page within {minutes} minutes. "
            "If you did not sign up for OrderWise, you can ignore this email.\n")
    try:
        mailer.send_email(pending.email, f"Your OrderWise code: {code}", body)
    except mailer.MailError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "We couldn't send the email. Check the address and try again.") from exc


def _send_new_code(pending: PendingSignup, now: datetime) -> SignupStarted:
    code = f"{secrets.randbelow(1_000_000):06d}"
    pending.code_hash = hash_pin(code)
    pending.attempts = 0
    pending.sent_at = now
    pending.expires_at = now + CODE_TTL
    _email_code(pending, code)
    return SignupStarted(signup_id=pending.id, email=pending.email,
                         expires_in_seconds=int(CODE_TTL.total_seconds()),
                         resend_after_seconds=int(RESEND_AFTER.total_seconds()))


@router.post("/signup", response_model=SignupStarted, status_code=status.HTTP_202_ACCEPTED)
def signup(body: SignupRequest, db: Session = Depends(get_db)):
    """Start a sign-up: check the details and email a code. The account is created by
    /auth/signup/verify."""
    name, email, phone = _clean(body)
    if body.role == "distributor":
        _check_distributor_code(body.signup_code)
    _check_free(db, email, phone)

    now = _now()
    # One sign-up in progress per email; also clear out ones abandoned long ago.
    db.execute(delete(PendingSignup).where(
        (PendingSignup.email == email) | (PendingSignup.expires_at < now - timedelta(days=1))))
    pending = PendingSignup(id=uuid.uuid4(), email=email, phone=phone, name=name, role=body.role,
                            password_hash=hash_pin(body.password))
    started = _send_new_code(pending, now)  # nothing is saved if the email cannot be sent
    db.add(pending)
    db.commit()
    return started


@router.post("/signup/resend", response_model=SignupStarted)
def resend_code(body: ResendCodeRequest, db: Session = Depends(get_db)):
    pending = db.get(PendingSignup, body.signup_id)
    if pending is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This sign-up has expired. Please start again.")
    now = _now()
    wait = (_aware(pending.sent_at) + RESEND_AFTER - now).total_seconds()
    if wait > 0:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            f"Wait {math.ceil(wait)} seconds before asking for another code.")
    started = _send_new_code(pending, now)
    db.commit()
    return started


@router.post("/signup/verify", response_model=LoginResponse)
def verify_signup(body: VerifySignupRequest, db: Session = Depends(get_db)):
    """Check the emailed code, create the account and log it in."""
    pending = db.get(PendingSignup, body.signup_id)
    if pending is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This sign-up has expired. Please start again.")
    if pending.attempts >= MAX_CODE_ATTEMPTS:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many wrong codes. Send a new code and try again.")
    if _aware(pending.expires_at) <= _now():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This code has expired. Send a new code.")
    if not verify_pin(body.code.strip(), pending.code_hash):
        pending.attempts += 1
        db.commit()
        left = MAX_CODE_ATTEMPTS - pending.attempts
        hint = f"{left} {'try' if left == 1 else 'tries'} left." if left else "Send a new code and try again."
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"That code is not right. {hint}")

    # Someone may have taken the email or the number since the code was sent.
    _check_free(db, pending.email, pending.phone)
    retailer_id = None
    if pending.role == "retailer":
        shop = Retailer(name=pending.name, phone=pending.phone, area="")
        db.add(shop)
        db.flush()
        retailer_id = shop.id
    user = User(phone=pending.phone, name=pending.name, role=pending.role, retailer_id=retailer_id,
                pin_hash=pending.password_hash, email=pending.email, email_verified_at=_now())
    db.add(user)
    db.delete(pending)
    try:
        db.commit()
    except IntegrityError as exc:  # the same check lost a race with another sign-up
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "This email or mobile number already has an account. Sign in instead.") from exc
    return LoginResponse(access_token=create_access_token(user.id, user.role), user=user)
