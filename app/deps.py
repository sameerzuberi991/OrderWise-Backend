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


def get_current_user(creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
                     db: Session = Depends(get_db)) -> User:
    unauthorised = HTTPException(status.HTTP_401_UNAUTHORIZED, "Not logged in",
                                 headers={"WWW-Authenticate": "Bearer"})
    if creds is None:
        raise unauthorised
    payload = decode_access_token(creds.credentials)
    if payload is None:
        raise unauthorised
    user = db.get(User, int(payload["sub"]))
    if user is None or not user.active:
        raise unauthorised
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
