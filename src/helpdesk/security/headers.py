"""Response security-header policy with an explicit local-development HSTS gate."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class SecurityHeaders:
    """Headers safe for this server-rendered, same-origin application."""

    content_security_policy: str = (
        "default-src 'self'; "
        "base-uri 'self'; "
        "form-action 'self'; "
        "frame-ancestors 'none'; "
        "object-src 'none'; "
        "script-src 'self'; "
        "style-src 'self'; "
        "img-src 'self' data:"
    )
    values: Mapping[str, str] = field(
        default_factory=lambda: {
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "strict-origin-when-cross-origin",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            "Cross-Origin-Opener-Policy": "same-origin",
            "Cross-Origin-Resource-Policy": "same-origin",
        }
    )

    def as_mapping(self, *, hsts: bool = False) -> dict[str, str]:
        headers = dict(self.values)
        headers["Content-Security-Policy"] = self.content_security_policy
        if hsts:
            headers["Strict-Transport-Security"] = "max-age=31536000"
        return headers


def apply_security_headers(
    response: object,
    *,
    policy: SecurityHeaders | None = None,
    hsts: bool = False,
) -> object:
    """Apply headers to any Starlette-compatible response and return it.

    Parent middleware should pass ``hsts=True`` only when the deployment is
    HTTPS-only.  HSTS on the current local HTTP development surface would
    persistently break local browser access.
    """

    header_values = (policy or SecurityHeaders()).as_mapping(hsts=hsts)
    headers = getattr(response, "headers", None)
    if headers is None:
        raise TypeError("response must expose mutable headers")
    for name, value in header_values.items():
        headers.setdefault(name, value)
    return response
