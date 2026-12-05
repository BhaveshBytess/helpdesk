"""Optional route-protection middleware for parent bootstrap integration."""

from __future__ import annotations

from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .service import AccountService, Capability, has_capability


def required_capability(path: str) -> Capability | None:
    """Return the least capability needed by an existing agent/admin route."""

    if path == "/api/import/email":
        return Capability.EDIT_TICKETS
    if path.startswith("/admin/routing-rules"):
        return Capability.MANAGE_ROUTING
    if path.startswith("/admin/"):
        return Capability.MANAGE_USERS
    if path == "/agent/reports" or path.startswith("/agent/reports/"):
        return Capability.VIEW_REPORTS
    if path == "/agent/queues" or path.startswith("/agent/queues/"):
        return Capability.VIEW_INBOX
    if path.startswith("/agent/tickets/") or path.startswith("/agent/reply-drafts/"):
        if any(
            marker in path
            for marker in (
                "/notes",
                "/corrections",
                "/severity-review",
                "/routing-review",
                "/status",
            )
        ):
            return Capability.EDIT_TICKETS
        if "/reply-drafts" in path or "/manual-reply" in path:
            return Capability.SEND_REPLIES
        return Capability.VIEW_INBOX
    if path.startswith("/agent/") or path.startswith("/api/"):
        return Capability.VIEW_INBOX
    return None


class AuthenticationMiddleware:
    """Protect existing routes without modifying route modules.

    The parent should install this middleware after importing auth models and
    provide the same session factory used by the existing routes.
    """

    def __init__(
        self, app, *, session_factory=None, login_path: str = "/login"
    ) -> None:
        self.app: ASGIApp = app
        self.session_factory = session_factory
        self.login_path = login_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        capability = required_capability(request.url.path)
        if capability is None:
            await self.app(scope, receive, send)
            return
        session_factory = self.session_factory
        if session_factory is None:
            from ..web import get_session_factory

            session_factory = get_session_factory()
        account = AccountService(session_factory).resolve_session(
            request.cookies.get("helpdesk_session")
        )
        request.state.account = account
        if account is None:
            if request.url.path.startswith("/api/"):
                response = JSONResponse(
                    {"detail": "authentication required"}, status_code=401
                )
                await response(scope, receive, send)
                return
            destination = f"{self.login_path}?next={quote(str(request.url.path))}"
            response = RedirectResponse(destination, status_code=303)
            await response(scope, receive, send)
            return
        if not has_capability(account, capability):
            response = JSONResponse(
                {"detail": "insufficient permissions"}, status_code=403
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
