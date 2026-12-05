"""Standalone login/logout routes for parent application registration."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session, sessionmaker

from ..request_security import csrf_protect, csrf_token
from ..web import templates
from .dependencies import get_auth_session_factory, get_current_account
from .models import UserAccount
from .service import AccountService

router = APIRouter()
SESSION_COOKIE = "helpdesk_session"
SESSION_MAX_AGE = 8 * 60 * 60


@router.get("/login")
@router.get("/auth/login")
def login_form(request: Request, next: str | None = None):
    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={
            "next": _safe_next(next) or "/",
            "error": None,
            "csrf_token": csrf_token(request),
        },
    )


@router.post("/login")
@router.post("/auth/login")
def login(
    request: Request,
    email: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    next: Annotated[str | None, Form()] = None,
    session_factory: sessionmaker[Session] = Depends(get_auth_session_factory),
    _: None = Depends(csrf_protect),
):
    account = AccountService(session_factory).authenticate(email, password)
    destination = _safe_next(next) or "/"
    if account is None:
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "next": destination,
                "error": "Invalid email or password.",
                "csrf_token": csrf_token(request),
            },
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    token, _ = AccountService(session_factory).create_session(account)
    response = RedirectResponse(destination, status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )
    return response


@router.post("/logout")
@router.post("/auth/logout")
def logout(
    request: Request,
    next: Annotated[str | None, Form()] = None,
    session_factory: sessionmaker[Session] = Depends(get_auth_session_factory),
    _: None = Depends(csrf_protect),
):
    AccountService(session_factory).revoke_session(request.cookies.get(SESSION_COOKIE))
    response = RedirectResponse(
        _safe_next(next) or "/login", status_code=status.HTTP_303_SEE_OTHER
    )
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.get("/auth/me")
def current_account(
    account: UserAccount | None = Depends(get_current_account),
):
    if account is None:
        return JSONResponse(
            {"detail": "authentication required"},
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Session"},
        )
    return {
        "id": account.id,
        "email": account.email,
        "display_name": account.display_name,
        "role": account.role,
    }


def _safe_next(value: str | None) -> str | None:
    if not value or not value.startswith("/") or value.startswith("//"):
        return None
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc or "\\" in value:
        return None
    return value
