"""Administrator-only account management routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from starlette.responses import RedirectResponse, Response

from ..audit import record_audit
from ..request_security import csrf_protect, csrf_token
from ..web import get_session_factory, templates
from .dependencies import require_capability
from .models import UserAccount
from .service import (
    AccountError,
    AccountService,
    Capability,
    Role,
)

router = APIRouter()


def _actor(account: UserAccount) -> str:
    return f"user:{account.id}"


def _audit(
    factory: sessionmaker[Session],
    *,
    actor: UserAccount,
    action: str,
    target: UserAccount | None = None,
) -> None:
    with factory.begin() as session:
        record_audit(
            session,
            actor=_actor(actor),
            action=action,
            entity_type="user_account",
            entity_id=target.id if target is not None else None,
            details={"role": target.role, "active": target.is_active}
            if target is not None
            else {},
        )


@router.get("/admin/users")
def users(
    request: Request,
    account: UserAccount = Depends(require_capability(Capability.MANAGE_USERS)),
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
) -> Response:
    with session_factory() as session:
        accounts = list(
            session.scalars(select(UserAccount).order_by(UserAccount.email)).all()
        )
    return templates.TemplateResponse(
        request=request,
        name="users.html",
        context={
            "request": request,
            "account": account,
            "accounts": accounts,
            "error": None,
            "csrf_token": csrf_token(request),
        },
    )


@router.post("/admin/users")
def create_user(
    request: Request,
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
    display_name: Annotated[str, Form()] = "",
    role: Annotated[str, Form()] = Role.AGENT.value,
    account: UserAccount = Depends(require_capability(Capability.MANAGE_USERS)),
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    try:
        created = AccountService(session_factory).create_account(
            email,
            password,
            role=role,
            display_name=display_name or None,
        )
        _audit(
            session_factory,
            actor=account,
            action="user_account_created",
            target=created,
        )
    except AccountError:
        with session_factory() as session:
            accounts = list(
                session.scalars(select(UserAccount).order_by(UserAccount.email)).all()
            )
        return templates.TemplateResponse(
            request=request,
            name="users.html",
            context={
                "request": request,
                "account": account,
                "accounts": accounts,
                "error": "Account could not be created.",
                "csrf_token": csrf_token(request),
            },
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    return RedirectResponse("/admin/users", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/admin/users/{account_id}/active")
def set_user_active(
    request: Request,
    account_id: int,
    active: Annotated[str, Form()],
    account: UserAccount = Depends(require_capability(Capability.MANAGE_USERS)),
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    del request
    try:
        service = AccountService(session_factory)
        target = (
            service.activate_account(account_id)
            if active.lower() in {"1", "true", "yes", "on"}
            else service.deactivate_account(account_id)
        )
        _audit(
            session_factory,
            actor=account,
            action="user_account_activated"
            if target.is_active
            else "user_account_deactivated",
            target=target,
        )
    except AccountError as exc:
        raise HTTPException(status_code=422, detail="account action rejected") from exc
    return RedirectResponse("/admin/users", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/admin/users/{account_id}/role")
def set_user_role(
    request: Request,
    account_id: int,
    role: Annotated[str, Form()],
    account: UserAccount = Depends(require_capability(Capability.MANAGE_USERS)),
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    del request
    try:
        target = AccountService(session_factory).set_role(account_id, role)
        _audit(
            session_factory,
            actor=account,
            action="user_account_role_changed",
            target=target,
        )
    except AccountError as exc:
        raise HTTPException(
            status_code=422, detail="account role change rejected"
        ) from exc
    return RedirectResponse("/admin/users", status_code=status.HTTP_303_SEE_OTHER)
