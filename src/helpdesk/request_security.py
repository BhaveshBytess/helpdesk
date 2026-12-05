"""Application composition for the isolated request-security primitives."""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any

import anyio
from fastapi import HTTPException, Request, status
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .security import (
    CSRF_COOKIE_NAME,
    CSRF_FORM_FIELD,
    CSRF_HEADER_NAME,
    CsrfTokenManager,
    InMemoryRateLimiter,
    apply_security_headers,
    client_identifier,
    validate_content_length,
    validate_csrf_request,
)

CSRF_SECRET_ENV = "HELPDESK_CSRF_SECRET"
COOKIE_SECURE_ENV = "HELPDESK_COOKIE_SECURE"
TRUSTED_PROXY_IPS_ENV = "HELPDESK_TRUSTED_PROXY_IPS"
MAX_REQUEST_BODY_BYTES = 256 * 1024


def csrf_token(request: Request) -> str:
    """Return the request-scoped token rendered into server-side forms."""

    token = getattr(request.state, "csrf_token", None)
    if isinstance(token, str) and token:
        return token
    cookie = request.cookies.get(CSRF_COOKIE_NAME)
    if cookie:
        return cookie
    token = _csrf_manager().issue()
    request.state.csrf_token = token
    return token


async def csrf_protect(request: Request) -> None:
    """FastAPI dependency for browser-authenticated state-changing requests."""

    token = request.headers.get(CSRF_HEADER_NAME)
    content_type = request.headers.get("content-type", "").lower()
    if token is None and (
        content_type.startswith("application/x-www-form-urlencoded")
        or content_type.startswith("multipart/form-data")
    ):
        form = await request.form()
        submitted = form.get(CSRF_FORM_FIELD)
        token = submitted if isinstance(submitted, str) else None
    try:
        validate_csrf_request(
            _csrf_manager(),
            cookie_token=request.cookies.get(CSRF_COOKIE_NAME),
            submitted_token=token,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF validation failed",
        ) from exc


_EPHEMERAL_CSRF_SECRET = secrets.token_bytes(32)


@lru_cache(maxsize=2)
def _csrf_manager_for(configured: str | None) -> CsrfTokenManager:
    secret = (
        configured.encode("utf-8") if configured is not None else _EPHEMERAL_CSRF_SECRET
    )
    return CsrfTokenManager(secret)


def _csrf_manager() -> CsrfTokenManager:
    return _csrf_manager_for(os.getenv(CSRF_SECRET_ENV))


def _trusted_proxy_ips() -> tuple[str, ...]:
    return tuple(
        value.strip()
        for value in os.getenv(TRUSTED_PROXY_IPS_ENV, "").split(",")
        if value.strip()
    )


class RequestSecurityMiddleware:
    """Bound request body, rate-limit selected writes, and set response headers."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
        hsts: bool = False,
        trusted_proxy_ips: Iterable[str] = (),
    ) -> None:
        if max_body_bytes <= 0:
            raise ValueError("max_body_bytes must be positive")
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.hsts = hsts
        self.trusted_proxy_ips = tuple(trusted_proxy_ips)
        self._limiters = {
            "login": InMemoryRateLimiter(limit=20, window_seconds=300),
            "ticket": InMemoryRateLimiter(limit=30, window_seconds=60),
            "import": InMemoryRateLimiter(limit=60, window_seconds=60),
            "reply": InMemoryRateLimiter(limit=30, window_seconds=600),
        }

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # FileResponse may select the optional ``pathsend`` ASGI extension,
        # but that extension cannot be wrapped reliably by every server or
        # response middleware. Force ordinary body messages so headers and
        # static-file bytes remain aligned.
        scope = {
            **scope,
            "extensions": {
                key: value
                for key, value in scope.get("extensions", {}).items()
                if key != "http.response.pathsend"
            },
        }

        messages: list[Message] | None = None
        if scope["method"].upper() not in {"GET", "HEAD"}:
            try:
                validate_content_length(
                    _HeaderView(scope.get("headers", [])),
                    max_bytes=self.max_body_bytes,
                )
                messages = await _read_bounded_body(receive, self.max_body_bytes)
            except ValueError as exc:
                response = PlainTextResponse(
                    f"Request rejected: {exc}",
                    status_code=413,
                )
                apply_security_headers(response, hsts=self.hsts)
                await response(scope, _empty_receive, send)
                return

        state = scope.setdefault("state", {})
        request = Request(
            scope,
            receive if messages is None else _replay_receive(messages),
        )
        token = request.cookies.get(CSRF_COOKIE_NAME)
        manager = _csrf_manager()
        if token is None:
            token = manager.issue()
        else:
            try:
                manager.validate(token)
            except ValueError:
                token = manager.issue()
        state["csrf_token"] = token

        limited = self._rate_limit(request)
        if limited is not None:
            apply_security_headers(limited, hsts=self.hsts)
            await limited(scope, _empty_receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                response = Response()
                response.raw_headers = headers
                apply_security_headers(response, hsts=self.hsts)
                headers = list(response.raw_headers)
                if CSRF_COOKIE_NAME.encode() not in {key.lower() for key, _ in headers}:
                    secure = _secure_cookie(request)
                    cookie = (
                        f"{CSRF_COOKIE_NAME}={token}; Path=/; Max-Age=3600; "
                        "HttpOnly; SameSite=Lax"
                    )
                    if secure:
                        cookie += "; Secure"
                    headers.append((b"set-cookie", cookie.encode("ascii")))
                message = {**message, "headers": headers}
            elif message["type"] == "http.response.pathsend":
                # Some ASGI servers advertise pathsend but do not emit the
                # referenced file when a send wrapper is installed. Convert
                # it to a regular body message so middleware remains
                # transparent for mounted static files.
                body = await anyio.to_thread.run_sync(Path(message["path"]).read_bytes)
                message = {
                    "type": "http.response.body",
                    "body": body,
                    "more_body": False,
                }
            await send(message)

        app_receive = receive if messages is None else _replay_receive(messages)
        await self.app(scope, app_receive, send_with_headers)

    def _rate_limit(self, request: Request) -> Response | None:
        if request.method != "POST":
            return None
        path = request.url.path
        policy = (
            "login"
            if path in {"/login", "/auth/login"}
            else "ticket"
            if path == "/tickets"
            else "import"
            if path == "/api/import/email"
            else "reply"
            if "reply-draft" in path or path.endswith("/manual-reply")
            else None
        )
        if policy is None:
            return None
        client = client_identifier(request, trusted_proxy_ips=self.trusted_proxy_ips)
        key = f"{policy}:{client}"
        decision = self._limiters[policy].check(key)
        if decision.allowed:
            return None
        return PlainTextResponse(
            "Too many requests. Please retry later.",
            status_code=429,
            headers={"Retry-After": str(decision.retry_after_seconds)},
        )


class _HeaderView:
    def __init__(self, raw_headers: list[tuple[bytes, bytes]]) -> None:
        self._headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in raw_headers
        }

    def get(self, key: str, default: Any = None) -> Any:
        return self._headers.get(key.lower(), default)


async def _read_bounded_body(receive: Receive, max_bytes: int) -> list[Message]:
    messages: list[Message] = []
    total = 0
    while True:
        message = await receive()
        messages.append(message)
        if message["type"] != "http.request":
            return messages
        body = message.get("body", b"")
        total += len(body)
        if total > max_bytes:
            raise ValueError("request body exceeds the configured limit")
        if not message.get("more_body", False):
            return messages


def _replay_receive(messages: list[Message]) -> Receive:
    remaining = iter(messages)

    async def receive() -> Message:
        try:
            return next(remaining)
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}

    return receive


async def _empty_receive() -> Message:
    return {"type": "http.disconnect"}


def _secure_cookie(request: Request) -> bool:
    configured = os.getenv(COOKIE_SECURE_ENV)
    if configured is not None:
        return configured.strip().lower() in {"1", "true", "yes", "on"}
    return request.url.scheme == "https"
