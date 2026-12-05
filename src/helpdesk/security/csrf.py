"""Stateless signed double-submit CSRF tokens.

The token is deliberately independent of authentication and sessions.  A
parent integration should issue one token per browser session, put it in a
cookie and render the same value into each state-changing form (or send it in
``X-CSRF-Token``).  Validation compares the cookie and submitted value and
also authenticates and expires the token.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from collections.abc import Callable

CSRF_COOKIE_NAME = "csrf_token"
CSRF_FORM_FIELD = "csrf_token"
CSRF_HEADER_NAME = "X-CSRF-Token"


class CsrfError(ValueError):
    """Raised when a CSRF token is missing, malformed, forged, or expired."""


class CsrfTokenManager:
    """Issue and validate bounded, signed CSRF tokens.

    ``clock`` and ``token_bytes`` are injectable so expiry and malformed-token
    cases can be tested without sleeping or relying on random output.
    """

    def __init__(
        self,
        secret: bytes | str,
        *,
        max_age_seconds: int = 3_600,
        clock: Callable[[], float] = time.time,
        token_bytes: Callable[[int], bytes] = secrets.token_bytes,
    ) -> None:
        if isinstance(secret, str):
            secret = secret.encode("utf-8")
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("CSRF secret must contain at least 32 bytes")
        if max_age_seconds <= 0:
            raise ValueError("CSRF max age must be positive")
        self._secret = secret
        self.max_age_seconds = max_age_seconds
        self._clock = clock
        self._token_bytes = token_bytes

    def _sign(self, value: bytes) -> bytes:
        return hmac.new(self._secret, value, hashlib.sha256).digest()

    def issue(self, *, now: int | None = None) -> str:
        """Create a URL-safe token containing a timestamp and random nonce."""

        timestamp = int(self._clock() if now is None else now)
        nonce = _encode(self._token_bytes(32))
        unsigned = f"{timestamp}.{nonce}".encode("ascii")
        signature = _encode(self._sign(unsigned))
        return f"{timestamp}.{nonce}.{signature}"

    def validate(
        self,
        token: str | None,
        *,
        expected: str | None = None,
        now: int | None = None,
    ) -> None:
        """Validate one token and optionally require a matching cookie token."""

        if not isinstance(token, str) or not token:
            raise CsrfError("CSRF token is required")
        if expected is not None and (
            not isinstance(expected, str) or not hmac.compare_digest(token, expected)
        ):
            raise CsrfError("CSRF token does not match the browser cookie")
        try:
            timestamp_text, nonce, signature = token.split(".")
            timestamp = int(timestamp_text)
            unsigned = f"{timestamp}.{nonce}".encode("ascii")
            provided_signature = _decode(signature)
            nonce_bytes = _decode(nonce)
        except (ValueError, UnicodeError):
            raise CsrfError("CSRF token is malformed") from None
        if len(nonce_bytes) != 32 or not hmac.compare_digest(
            self._sign(unsigned), provided_signature
        ):
            raise CsrfError("CSRF token is invalid")
        current = int(self._clock() if now is None else now)
        age = current - timestamp
        if age < 0 or age > self.max_age_seconds:
            raise CsrfError("CSRF token has expired")


def validate_csrf_request(
    manager: CsrfTokenManager,
    *,
    cookie_token: str | None,
    submitted_token: str | None,
) -> None:
    """Validate the cookie/submitted-token pair used by a state-changing route."""

    if not cookie_token:
        raise CsrfError("CSRF cookie is required")
    manager.validate(submitted_token, expected=cookie_token)


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(value: str) -> bytes:
    if not value or any(character not in _URLSAFE for character in value):
        raise ValueError("invalid base64")
    padded = value + "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


_URLSAFE = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
