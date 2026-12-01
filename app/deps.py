"""FastAPI dependencies for login and roles.

    @router.get("/khata")
    def my_khata(retailer_id: int = Depends(current_retailer_id)): ...

    @router.get("/orders", dependencies=[Depends(require_role("distributor"))])
"""
from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import decode_access_token

_bearer = HTTPBearer(auto_error=False)


def user_for_token(db: Session, token: str) -> Optional[User]:
    """The active user a login token belongs to, or None. Shared by the bearer header
    and the chat WebSocket, which sends its token in its first frame instead."""
    payload = decode_access_token(token)
    if payload is None:
        return None
    user = db.get(User, int(payload["sub"]))
    return user if user is not None and user.active else None


def get_current_user(creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
                     db: Session = Depends(get_db)) -> User:
    user = user_for_token(db, creds.credentials) if creds is not None else None
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not logged in", headers={"WWW-Authenticate": "Bearer"})
    return user


def require_role(*roles: str):
    """Allow only the given roles ('retailer', 'distributor')."""
    def check(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You do not have access to this")
        return user
    return check


def current_retailer_id(user: User = Depends(require_role("retailer"))) -> int:
    """The logged-in retailer's id. Use it in every retailer query so a retailer
    only ever sees their own data; never take a retailer id from the request."""
    if user.retailer_id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This login is not linked to a retailer")
    return user.retailer_id
