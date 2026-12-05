"""Validated application configuration with explicit source precedence.

Configuration is intentionally a pure boundary.  Loading it does not create
engines, contact providers, or otherwise perform I/O.  The parent bootstrap
can use :func:`load_config` when it is ready to replace the existing direct
environment reads.

Precedence is always:

``call-site overrides > persisted admin overrides > environment > defaults``.

Call-site and persisted overrides use the canonical field names documented by
the dataclasses below.  Environment names are the ``HELPDESK_*`` names
handled in :func:`load_config`.
"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from .provider_settings import ProviderSettings

DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_DATABASE_URL = "sqlite:///helpdesk.db"
DEFAULT_MAX_REQUEST_BODY_BYTES = 256 * 1024
MAX_TRUSTED_PROXY_IPS = 16
MAX_REQUEST_BODY_BYTES = 16 * 1024 * 1024

_HOSTNAME_RE = re.compile(
    r"(?=.{1,253}\Z)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z"
)
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


class ConfigurationError(ValueError):
    """Raised when an application setting is missing or outside its bounds."""


@dataclass(frozen=True)
class SecuritySettings:
    """Validated request and browser security settings."""

    csrf_secret: str | None = field(default=None, repr=False)
    cookie_secure: bool = False
    enable_hsts: bool = False
    trusted_proxy_ips: tuple[str, ...] = ()
    max_request_body_bytes: int = DEFAULT_MAX_REQUEST_BODY_BYTES

    def __post_init__(self) -> None:
        if self.csrf_secret is not None:
            if (
                not isinstance(self.csrf_secret, str)
                or len(self.csrf_secret.encode("utf-8")) < 32
            ):
                raise ConfigurationError(
                    "HELPDESK_CSRF_SECRET must contain at least 32 bytes."
                )
        if not isinstance(self.cookie_secure, bool) or not isinstance(
            self.enable_hsts, bool
        ):
            raise ConfigurationError("security boolean settings are invalid.")
        if not 1 <= self.max_request_body_bytes <= MAX_REQUEST_BODY_BYTES:
            raise ConfigurationError(
                "max_request_body_bytes must be between 1 and 16777216."
            )
        if len(self.trusted_proxy_ips) > MAX_TRUSTED_PROXY_IPS:
            raise ConfigurationError(
                f"trusted_proxy_ips must contain at most {MAX_TRUSTED_PROXY_IPS} "
                "addresses."
            )
        for address in self.trusted_proxy_ips:
            try:
                ipaddress.ip_address(address)
            except ValueError:
                raise ConfigurationError(
                    "trusted proxy addresses must be IPs."
                ) from None

    def redacted(self) -> dict[str, Any]:
        """Return a display-safe mapping; secret values are never included."""

        return {
            "csrf_secret_configured": self.csrf_secret is not None,
            "cookie_secure": self.cookie_secure,
            "enable_hsts": self.enable_hsts,
            "trusted_proxy_ips": list(self.trusted_proxy_ips),
            "max_request_body_bytes": self.max_request_body_bytes,
        }


@dataclass(frozen=True)
class AppConfig:
    """The complete validated application configuration snapshot."""

    bind_host: str = DEFAULT_BIND_HOST
    port: int = DEFAULT_PORT
    database_url: str = DEFAULT_DATABASE_URL
    security: SecuritySettings = field(default_factory=SecuritySettings)
    provider: ProviderSettings | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "bind_host", _validate_bind_host(self.bind_host))
        object.__setattr__(self, "port", _validate_port(self.port))
        object.__setattr__(
            self, "database_url", _validate_database_url(self.database_url)
        )
        if not isinstance(self.security, SecuritySettings):
            raise ConfigurationError("security settings are invalid.")

    def redacted(self) -> dict[str, Any]:
        """Return a JSON-friendly representation without secret material."""

        return {
            "bind_host": self.bind_host,
            "port": self.port,
            "database_url": self.database_url,
            "security": self.security.redacted(),
            "provider": (None if self.provider is None else self.provider.redacted()),
        }

    def __repr__(self) -> str:
        return f"AppConfig({self.redacted()!r})"

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
    ) -> AppConfig:
        """Build a snapshot from environment values and safe defaults."""

        return load_config(environ=environ)


def load_config(
    *,
    overrides: Mapping[str, object] | None = None,
    persisted: Mapping[str, object] | None = None,
    environ: Mapping[str, str] | None = None,
) -> AppConfig:
    """Resolve and validate configuration without performing external I/O."""

    explicit = dict(overrides or {})
    stored = dict(persisted or {})
    values = environ if environ is not None else os.environ

    def resolve(name: str, env_name: str, default: object) -> object:
        if name in explicit:
            return explicit[name]
        if name in stored:
            return stored[name]
        return values.get(env_name, default)

    from .provider_settings import ProviderSettings

    security = SecuritySettings(
        csrf_secret=_optional_text(
            resolve("csrf_secret", "HELPDESK_CSRF_SECRET", None),
            field_name="csrf_secret",
        ),
        cookie_secure=_boolean(
            resolve("cookie_secure", "HELPDESK_COOKIE_SECURE", False),
            field_name="cookie_secure",
        ),
        enable_hsts=_boolean(
            resolve("enable_hsts", "HELPDESK_ENABLE_HSTS", False),
            field_name="enable_hsts",
        ),
        trusted_proxy_ips=_ip_list(
            resolve("trusted_proxy_ips", "HELPDESK_TRUSTED_PROXY_IPS", "")
        ),
        max_request_body_bytes=_integer(
            resolve(
                "max_request_body_bytes",
                "HELPDESK_MAX_REQUEST_BODY_BYTES",
                DEFAULT_MAX_REQUEST_BODY_BYTES,
            ),
            field_name="max_request_body_bytes",
        ),
    )
    provider = ProviderSettings.from_sources(
        overrides={
            key.removeprefix("provider.") if key.startswith("provider.") else key: value
            for key, value in {**stored, **explicit}.items()
            if key.startswith("provider.")
            or key
            in {
                "enabled",
                "endpoint",
                "model",
                "api_key_env",
                "allowed_hosts",
                "require_https",
                "timeout_seconds",
                "max_response_bytes",
                "max_output_chars",
                "max_tokens",
                "temperature",
            }
        },
        environ=values,
    )
    return AppConfig(
        bind_host=resolve("bind_host", "HELPDESK_BIND_HOST", DEFAULT_BIND_HOST),
        port=_integer(
            resolve("port", "HELPDESK_PORT", DEFAULT_PORT), field_name="port"
        ),
        database_url=resolve(
            "database_url", "HELPDESK_DATABASE_URL", DEFAULT_DATABASE_URL
        ),
        security=security,
        provider=provider,
    )


def _validate_bind_host(value: object) -> str:
    if not isinstance(value, str):
        raise ConfigurationError("bind_host must be text.")
    candidate = value.strip()
    if not candidate or any(ord(character) < 32 for character in candidate):
        raise ConfigurationError("bind_host must be a non-empty hostname or IP.")
    if candidate in {"0.0.0.0", "::"}:
        return candidate
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        if not _HOSTNAME_RE.fullmatch(candidate.rstrip(".")):
            raise ConfigurationError(
                "bind_host must be a valid hostname or IP."
            ) from None
    return candidate


def _validate_port(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigurationError("port must be an integer.")
    if not 1 <= value <= 65_535:
        raise ConfigurationError("port must be between 1 and 65535.")
    return value


def _validate_database_url(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError("database_url must be non-empty text.")
    candidate = value.strip()
    parsed = urlsplit(candidate)
    if parsed.scheme not in {"sqlite", "sqlite+pysqlite"}:
        raise ConfigurationError("database_url must use the supported SQLite driver.")
    if parsed.netloc or parsed.query or parsed.fragment:
        raise ConfigurationError(
            "database_url must be a local SQLite URL without query or fragment."
        )
    if not parsed.path and candidate not in {"sqlite://", "sqlite+pysqlite://"}:
        raise ConfigurationError("database_url must include a SQLite database path.")
    return candidate


def _optional_text(value: object, *, field_name: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ConfigurationError(f"{field_name} must be text.")
    return value


def _boolean(value: object, *, field_name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_VALUES:
            return True
        if normalized in _FALSE_VALUES:
            return False
    raise ConfigurationError(f"{field_name} must be a boolean.")


def _integer(value: object, *, field_name: str) -> int:
    if isinstance(value, bool):
        raise ConfigurationError(f"{field_name} must be an integer.")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ConfigurationError(f"{field_name} must be an integer.") from None


def _ip_list(value: object) -> tuple[str, ...]:
    if value is None or value == "":
        return ()
    values = value.split(",") if isinstance(value, str) else value
    if not isinstance(values, (tuple, list, set, frozenset)):
        raise ConfigurationError("trusted_proxy_ips must be a comma-separated list.")
    if len(values) > MAX_TRUSTED_PROXY_IPS:
        raise ConfigurationError(
            f"trusted_proxy_ips must contain at most {MAX_TRUSTED_PROXY_IPS} addresses."
        )
    result: list[str] = []
    for item in values:
        if not isinstance(item, str) or not item.strip():
            raise ConfigurationError("trusted_proxy_ips contains an invalid address.")
        address = item.strip()
        try:
            result.append(str(ipaddress.ip_address(address)))
        except ValueError:
            raise ConfigurationError(
                "trusted_proxy_ips must contain only IPs."
            ) from None
    return tuple(dict.fromkeys(result))
