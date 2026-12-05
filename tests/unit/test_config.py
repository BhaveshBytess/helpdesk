import pytest

from helpdesk.config import (
    AppConfig,
    ConfigurationError,
    SecuritySettings,
    load_config,
)


def test_config_precedence_is_override_then_persisted_then_environment() -> None:
    config = load_config(
        overrides={"port": 9100},
        persisted={"bind_host": "0.0.0.0", "port": 9000},
        environ={
            "HELPDESK_BIND_HOST": "localhost",
            "HELPDESK_PORT": "8001",
        },
    )

    assert config.bind_host == "0.0.0.0"
    assert config.port == 9100


def test_config_reads_security_and_database_values_without_io() -> None:
    config = AppConfig.from_env(
        {
            "HELPDESK_BIND_HOST": "localhost",
            "HELPDESK_PORT": "8443",
            "HELPDESK_DATABASE_URL": "sqlite:///tmp/helpdesk.db",
            "HELPDESK_CSRF_SECRET": "s" * 32,
            "HELPDESK_COOKIE_SECURE": "true",
            "HELPDESK_ENABLE_HSTS": "1",
            "HELPDESK_TRUSTED_PROXY_IPS": "192.0.2.10, 2001:db8::10",
            "HELPDESK_MAX_REQUEST_BODY_BYTES": "4096",
        }
    )

    assert config.bind_host == "localhost"
    assert config.port == 8443
    assert config.database_url == "sqlite:///tmp/helpdesk.db"
    assert config.security.cookie_secure is True
    assert config.security.enable_hsts is True
    assert config.security.trusted_proxy_ips == ("192.0.2.10", "2001:db8::10")
    assert config.security.max_request_body_bytes == 4096


def test_redacted_config_never_contains_the_csrf_secret() -> None:
    secret = "do-not-display-" + "x" * 24
    config = load_config(
        overrides={"csrf_secret": secret},
        environ={},
    )

    redacted = repr(config)
    assert secret not in redacted
    assert config.redacted()["security"]["csrf_secret_configured"] is True


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("port", 0),
        ("port", 65_536),
        ("bind_host", "https://example.test"),
        ("database_url", "postgresql://db/helpdesk"),
        ("max_request_body_bytes", 0),
        ("trusted_proxy_ips", "not-an-ip"),
    ],
)
def test_invalid_application_settings_fail_closed(field, value) -> None:
    with pytest.raises(ConfigurationError):
        load_config(overrides={field: value}, environ={})


def test_security_settings_reject_short_csrf_secrets() -> None:
    with pytest.raises(ConfigurationError):
        SecuritySettings(csrf_secret="short")


def test_config_bounds_explicit_trusted_proxy_allowlist() -> None:
    addresses = tuple(f"192.0.2.{index}" for index in range(1, 18))

    with pytest.raises(ConfigurationError, match="at most"):
        SecuritySettings(trusted_proxy_ips=addresses)

    with pytest.raises(ConfigurationError, match="at most"):
        load_config(environ={"HELPDESK_TRUSTED_PROXY_IPS": ",".join(addresses)})
