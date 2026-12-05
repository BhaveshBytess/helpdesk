"""Trusted actor resolution for audit events and historical development data."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request
from sqlalchemy.orm import Session, sessionmaker

from .service import AccountService, Role

DEVELOPMENT_ACTOR = "development-actor"
_LOCAL_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


@dataclass(frozen=True)
class ActorIdentity:
    """An actor selected from a trusted session, never from request input."""

    reference: str
    display_name: str
    role: str
    authenticated: bool


class ActorResolutionError(PermissionError):
    """Raised when a request has no trusted actor."""


def resolve_actor(
    request: Request,
    session_factory: sessionmaker[Session],
    *,
    allow_development: bool = False,
) -> ActorIdentity:
    """Resolve the actor from the signed-by-database session cookie.

    The function deliberately has no ``actor`` argument.  Form, query, and
    header values therefore cannot spoof audit identity.  The legacy
    development actor is available only for an explicitly enabled localhost
    integration path.
    """

    account = AccountService(session_factory).resolve_session(
        request.cookies.get("helpdesk_session")
    )
    if account is not None:
        return ActorIdentity(
            reference=f"user:{account.id}",
            display_name=account.display_name,
            role=account.role,
            authenticated=True,
        )
    if allow_development and _is_local_request(request):
        return ActorIdentity(
            reference=DEVELOPMENT_ACTOR,
            display_name="Development actor",
            role=Role.ADMIN.value,
            authenticated=False,
        )
    raise ActorResolutionError("authenticated actor required")


def request_actor(request: Request, *, allow_development: bool = False) -> str:
    """Return the account identity placed on request state by auth middleware."""

    account = getattr(request.state, "account", None)
    if account is not None and account.is_active:
        return f"user:{account.id}"
    if allow_development and _is_local_request(request):
        return DEVELOPMENT_ACTOR
    raise ActorResolutionError("authenticated actor required")


def _is_local_request(request: Request) -> bool:
    return request.client is not None and request.client.host in _LOCAL_HOSTS
