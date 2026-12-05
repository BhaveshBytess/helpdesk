"""FastAPI dependencies for authenticated accounts and capabilities."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session, sessionmaker

from ..web import get_session_factory
from .models import UserAccount
from .service import AccountService, Capability, has_capability


def get_auth_session_factory() -> sessionmaker[Session]:
    """Integration seam for tests and the parent application bootstrap."""

    return get_session_factory()


def get_current_account(
    request: Request,
    session_factory: Annotated[
        sessionmaker[Session], Depends(get_auth_session_factory)
    ],
) -> UserAccount | None:
    account = AccountService(session_factory).resolve_session(
        request.cookies.get("helpdesk_session")
    )
    request.state.account = account
    return account


def require_account(
    account: Annotated[UserAccount | None, Depends(get_current_account)],
) -> UserAccount:
    if account is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authentication required",
            headers={"WWW-Authenticate": "Session"},
        )
    return account


def require_capability(capability: Capability | str) -> Callable[..., UserAccount]:
    """Build a dependency that fails closed for inactive/unknown roles."""

    def dependency(
        account: Annotated[UserAccount, Depends(require_account)],
    ) -> UserAccount:
        if not has_capability(account, capability):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="insufficient permissions",
            )
        return account

    return dependency
