"""Bounded request, redirect, and outbound-provider validation helpers."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from urllib.parse import unquote, urlsplit


class RequestInputError(ValueError):
    """Raised when untrusted request input violates a declared bound."""


class BodyLimitError(RequestInputError):
    """Raised when a request body is absent, malformed, or too large."""


class RedirectTargetError(RequestInputError):
    """Raised when a redirect is not an allowed local application target."""


class ProviderEndpointError(RequestInputError):
    """Raised when an outbound provider endpoint is not explicitly safe."""


def validate_content_length(
    headers: object,
    *,
    max_bytes: int,
    required: bool = False,
) -> int | None:
    """Validate a Content-Length header before parsing a request body."""

    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    value = headers.get("content-length") if headers is not None else None
    if value is None:
        if required:
            raise BodyLimitError("Content-Length is required")
        return None
    try:
        length = int(value)
    except (TypeError, ValueError):
        raise BodyLimitError("Content-Length is invalid") from None
    if length < 0:
        raise BodyLimitError("Content-Length is invalid")
    if length > max_bytes:
        raise BodyLimitError("request body exceeds the configured limit")
    return length


def validate_text(
    value: object,
    *,
    field: str = "value",
    max_length: int,
    min_length: int = 0,
    strip: bool = True,
    allow_controls: Iterable[str] = ("\n", "\r", "\t"),
) -> str:
    """Validate text without normalising or transliterating Unicode content."""

    if max_length < min_length or min_length < 0:
        raise ValueError("text length bounds are invalid")
    if not isinstance(value, str):
        raise RequestInputError(f"{field} must be text")
    candidate = value.strip() if strip else value
    if len(candidate) < min_length:
        raise RequestInputError(f"{field} is too short")
    if len(candidate) > max_length:
        raise RequestInputError(f"{field} is too long")
    allowed = set(allow_controls)
    if any(ord(character) < 32 and character not in allowed for character in candidate):
        raise RequestInputError(f"{field} contains unsupported control characters")
    return candidate


def validate_local_redirect(
    target: object,
    *,
    allowed_prefixes: tuple[str, ...] = ("/",),
) -> str:
    """Accept only same-origin absolute paths under an allowed prefix."""

    if not isinstance(target, str) or not target:
        raise RedirectTargetError("redirect target is required")
    if any(ord(character) < 32 for character in target):
        raise RedirectTargetError("redirect target contains control characters")
    if "\\" in target:
        raise RedirectTargetError("redirect target contains a backslash")
    parsed = urlsplit(target)
    decoded_path = unquote(parsed.path)
    if any(ord(character) < 32 for character in decoded_path):
        raise RedirectTargetError("redirect target contains encoded controls")
    if "\\" in decoded_path:
        raise RedirectTargetError("redirect target contains an encoded backslash")
    if parsed.scheme or parsed.netloc or not parsed.path.startswith("/"):
        raise RedirectTargetError("redirect target must be a local path")
    if decoded_path.startswith("//") or parsed.path.startswith("//"):
        raise RedirectTargetError("redirect target must not be protocol-relative")
    if not allowed_prefixes or not any(
        parsed.path == prefix.rstrip("/")
        or parsed.path.startswith(prefix.rstrip("/") + "/")
        for prefix in allowed_prefixes
    ):
        raise RedirectTargetError("redirect target is outside the allowed paths")
    return target


def validate_provider_endpoint(
    endpoint: object,
    *,
    allowed_hosts: Iterable[str] = (),
    allow_loopback: bool = True,
    require_https: bool = False,
) -> str:
    """Validate a provider URL against an explicit hostname policy.

    By default only loopback hosts are accepted, which is appropriate for the
    current local development surface.  Production integration must provide an
    exact ``allowed_hosts`` list, use HTTPS, and enforce outbound egress policy
    outside this helper.  DNS is intentionally not resolved here: resolving
    once during config validation does not prevent DNS rebinding at connect
    time.
    """

    if not isinstance(endpoint, str) or not endpoint.strip():
        raise ProviderEndpointError("provider endpoint is required")
    value = endpoint.strip()
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ProviderEndpointError("provider endpoint must use HTTP or HTTPS")
    if require_https and parsed.scheme != "https":
        raise ProviderEndpointError("provider endpoint must use HTTPS")
    if (
        parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or any(ord(character) < 32 for character in value)
    ):
        raise ProviderEndpointError(
            "provider endpoint must not contain credentials, query, or fragment"
        )
    try:
        host = parsed.hostname.encode("idna").decode("ascii").lower()
        port = parsed.port
    except (UnicodeError, ValueError):
        raise ProviderEndpointError("provider endpoint host is invalid") from None
    if port is not None and not 1 <= port <= 65_535:
        raise ProviderEndpointError("provider endpoint port is invalid")
    allowed = {item.strip().lower().rstrip(".") for item in allowed_hosts}
    is_loopback = _is_loopback(host)
    if not is_loopback and parsed.scheme != "https":
        raise ProviderEndpointError("non-loopback provider endpoints must use HTTPS")
    if host not in allowed and not (allow_loopback and is_loopback):
        raise ProviderEndpointError(
            "provider endpoint host is not in the configured allowlist"
        )
    return value


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
