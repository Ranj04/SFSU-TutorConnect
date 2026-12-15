"""
dependencies.py
---------------
Reusable FastAPI dependencies for authentication and authorization.

`get_current_user` resolves the acting principal from the Bearer token on the
request and is the single source of truth for "who is calling". Routes must
derive identity from this dependency and never trust a client-supplied user_id.

`get_current_admin` additionally requires the user to have the is_admin flag,
gating moderation endpoints.

Contributors: Ranjiv Jithendran
"""
from typing import Optional

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import User
from app.services.tokens import verify_access_token

_UNAUTHENTICATED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)


def get_optional_current_user(
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db),
) -> Optional[User]:
    """
    Resolve a user when a Bearer token is present.

    A missing header represents an anonymous caller and returns ``None``. A
    supplied but malformed, invalid, or expired credential still raises 401;
    inactive accounts still raise 403.
    """
    if authorization is None:
        return None

    if not authorization.lower().startswith("bearer "):
        raise _UNAUTHENTICATED

    token = authorization[len("bearer "):].strip()
    user_id = verify_access_token(token)
    if user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise _UNAUTHENTICATED

    if user.account_status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Account is {user.account_status}",
        )

    return user


def get_current_user(
    current_user: Optional[User] = Depends(get_optional_current_user),
) -> User:
    """Require and return the authenticated user."""
    if current_user is None:
        raise _UNAUTHENTICATED
    return current_user


def get_current_admin(current_user: User = Depends(get_current_user)) -> User:
    """Require that the authenticated user is an administrator."""
    if not getattr(current_user, "is_admin", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )
    return current_user
