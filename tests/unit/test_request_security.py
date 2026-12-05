from types import SimpleNamespace

import pytest
from starlette.responses import Response

from helpdesk.security import (
    BodyLimitError,
    CsrfError,
    CsrfTokenManager,
    InMemoryRateLimiter,
    ProviderEndpointError,
    RateLimitError,
    RedirectTargetError,
    SecurityHeaders,
    apply_security_headers,
    client_identifier,
    validate_content_length,
    validate_csrf_request,
    validate_local_redirect,
    validate_provider_endpoint,
    validate_text,
)


def test_csrf_token_is_signed_expiring_and_double_submit_bound() -> None:
    now = [100]
    manager = CsrfTokenManager(
        "a" * 32,
        max_age_seconds=10,
        clock=lambda: now[0],
        token_bytes=lambda size: b"n" * size,
    )
    token = manager.issue()

    manager.validate(token)
    validate_csrf_request(manager, cookie_token=token, submitted_token=token)

    with pytest.raises(CsrfError):
        validate_csrf_request(manager, cookie_token=token, submitted_token=None)
    with pytest.raises(CsrfError):
        manager.validate(token[:-1] + "x")

    now[0] = 110
    manager.validate(token)
    now[0] = 111
    with pytest.raises(CsrfError, match="expired"):
        manager.validate(token)


def test_csrf_rejects_future_and_short_secrets() -> None:
    with pytest.raises(ValueError):
        CsrfTokenManager("short")

    now = [10]
    manager = CsrfTokenManager("b" * 32, clock=lambda: now[0])
    token = manager.issue(now=11)
    with pytest.raises(CsrfError, match="expired"):
        manager.validate(token)


def test_security_headers_are_explicit_and_hsts_is_opt_in() -> None:
    response = Response("ok")
    assert apply_security_headers(response) is response
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "unsafe-inline" not in response.headers["Content-Security-Policy"]
    assert "Strict-Transport-Security" not in response.headers

    apply_security_headers(response, hsts=True)
    assert response.headers["Strict-Transport-Security"] == "max-age=31536000"
    custom = SecurityHeaders(values={"X-Test": "value"})
    assert custom.as_mapping()["X-Test"] == "value"


def test_rate_limiter_is_sliding_window_and_time_injectable() -> None:
    now = [0.0]
    limiter = InMemoryRateLimiter(
        limit=2, window_seconds=10, max_keys=2, clock=lambda: now[0]
    )
    assert limiter.check("client").allowed
    decision = limiter.check("client")
    assert decision.allowed
    blocked = limiter.check("client")
    assert not blocked.allowed
    assert blocked.remaining == 0
    assert blocked.retry_after_seconds == 10

    now[0] = 10.1
    assert limiter.check("client").allowed
    limiter.check("other")
    limiter.check("third")
    assert len(limiter._events) <= 2


def test_rate_limiter_rejects_invalid_configuration_and_cost() -> None:
    with pytest.raises(RateLimitError):
        InMemoryRateLimiter(limit=0)
    limiter = InMemoryRateLimiter(limit=2)
    with pytest.raises(RateLimitError):
        limiter.check("", cost=1)
    with pytest.raises(RateLimitError):
        limiter.check("client", cost=3)


def test_client_identifier_ignores_untrusted_forwarded_headers() -> None:
    request = SimpleNamespace(
        client=SimpleNamespace(host="203.0.113.10"),
        headers={"x-forwarded-for": "198.51.100.4"},
    )
    assert client_identifier(request) == "203.0.113.10"
    assert (
        client_identifier(request, trusted_proxy_ips=("203.0.113.10",))
        == "198.51.100.4"
    )
    request.headers["x-forwarded-for"] = "not-an-ip, 198.51.100.5"
    assert (
        client_identifier(request, trusted_proxy_ips=("203.0.113.10",))
        == "198.51.100.5"
    )


def test_content_length_and_text_bounds_preserve_native_scripts() -> None:
    assert validate_content_length({"content-length": "12"}, max_bytes=12) == 12
    assert validate_content_length({}, max_bytes=12) is None
    with pytest.raises(BodyLimitError):
        validate_content_length({"content-length": "13"}, max_bytes=12)
    with pytest.raises(BodyLimitError):
        validate_content_length({"content-length": "not-a-number"}, max_bytes=12)

    text = "नमस्ते বাংলা"
    assert validate_text(text, field="message", max_length=20) == text
    with pytest.raises(ValueError):
        validate_text("x", max_length=0, min_length=1)
    with pytest.raises(ValueError):
        validate_text("x\x00", max_length=10)


@pytest.mark.parametrize(
    "target",
    ["/agent/queues", "/agent/queues?page=2", "/agent/tickets/HD-1"],
)
def test_local_redirect_accepts_same_origin_paths(target: str) -> None:
    assert validate_local_redirect(target) == target


@pytest.mark.parametrize(
    "target",
    [
        "https://attacker.example/",
        "//attacker.example",
        r"/\\attacker",
        "/%2f%2fattacker",
    ],
)
def test_local_redirect_rejects_external_or_ambiguous_paths(target: str) -> None:
    with pytest.raises(RedirectTargetError):
        validate_local_redirect(target)


def test_provider_endpoint_defaults_to_loopback_and_supports_exact_allowlists() -> None:
    assert validate_provider_endpoint("http://localhost:9000/v1") == (
        "http://localhost:9000/v1"
    )
    assert validate_provider_endpoint("http://127.0.0.1:9000/v1") == (
        "http://127.0.0.1:9000/v1"
    )
    assert (
        validate_provider_endpoint(
            "https://provider.example/v1",
            allowed_hosts=("provider.example",),
            require_https=True,
        )
        == "https://provider.example/v1"
    )
    with pytest.raises(ProviderEndpointError):
        validate_provider_endpoint("https://provider.example/v1")


def test_non_loopback_provider_endpoint_requires_https() -> None:
    with pytest.raises(ProviderEndpointError, match="HTTPS"):
        validate_provider_endpoint(
            "http://provider.example/v1",
            allowed_hosts=("provider.example",),
        )


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://localhost:9000/v1?api_key=secret",
        "http://user:pass@localhost:9000/v1",
        "http://10.0.0.1:9000/v1",
        "ftp://localhost:9000/v1",
    ],
)
def test_provider_endpoint_rejects_unsafe_forms(endpoint: str) -> None:
    with pytest.raises(ProviderEndpointError):
        validate_provider_endpoint(endpoint)
