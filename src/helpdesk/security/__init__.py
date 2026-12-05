"""Small, dependency-free request-security building blocks.

The application entrypoint owns composition.  These modules intentionally do
not register middleware, alter routes, or create global state on import.
"""

from .csrf import (
    CSRF_COOKIE_NAME,
    CSRF_FORM_FIELD,
    CSRF_HEADER_NAME,
    CsrfError,
    CsrfTokenManager,
    validate_csrf_request,
)
from .headers import SecurityHeaders, apply_security_headers
from .rate_limit import (
    InMemoryRateLimiter,
    RateLimitDecision,
    RateLimitError,
    client_identifier,
)
from .validation import (
    BodyLimitError,
    ProviderEndpointError,
    RedirectTargetError,
    RequestInputError,
    validate_content_length,
    validate_local_redirect,
    validate_provider_endpoint,
    validate_text,
)

__all__ = [
    "CSRF_COOKIE_NAME",
    "CSRF_FORM_FIELD",
    "CSRF_HEADER_NAME",
    "BodyLimitError",
    "CsrfError",
    "CsrfTokenManager",
    "InMemoryRateLimiter",
    "ProviderEndpointError",
    "RateLimitDecision",
    "RateLimitError",
    "RedirectTargetError",
    "RequestInputError",
    "SecurityHeaders",
    "apply_security_headers",
    "client_identifier",
    "validate_content_length",
    "validate_csrf_request",
    "validate_local_redirect",
    "validate_provider_endpoint",
    "validate_text",
]
