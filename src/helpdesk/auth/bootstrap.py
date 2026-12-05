"""Explicit, repeat-safe administrator bootstrap operation."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .models import UserAccount
from .service import AccountExistsError, AccountService, Role


def bootstrap_admin(
    factory: sessionmaker[Session],
    email: str,
    password: str,
    *,
    display_name: str | None = None,
) -> UserAccount:
    """Create the first administrator, or return the existing matching admin.

    The password is never stored or returned by this operation. A mismatching
    existing account is rejected instead of silently changing credentials.
    """

    with factory() as session:
        existing = session.scalar(
            select(UserAccount).where(UserAccount.email == email.strip().casefold())
        )
    if existing is not None:
        if existing.role != Role.ADMIN.value or not existing.is_active:
            raise AccountExistsError(
                "the bootstrap account is not an active administrator"
            )
        if AccountService(factory).authenticate(email, password) is None:
            raise AccountExistsError("the bootstrap account already exists")
        return existing
    return AccountService(factory).create_account(
        email,
        password,
        role=Role.ADMIN,
        display_name=display_name,
    )
