"""Validated, redacted settings for the optional reply provider.

This module only describes provider configuration.  It never constructs a
transport or performs a network call.  Provider endpoint validation delegates
to the existing exact-host/loopback policy so settings cannot broaden egress
implicitly.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from .security import ProviderEndpointError, validate_provider_endpoint

MAX_TIMEOUT_SECONDS = 120.0
MIN_TIMEOUT_SECONDS = 0.1
MAX_GENERATION_TOKENS = 8192
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_OUTPUT_CHARS = 100_000
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RESPONSE_BYTES = 65_536
DEFAULT_MAX_OUTPUT_CHARS = 4_000
DEFAULT_MAX_TOKENS = 512
DEFAULT_TEMPERATURE = 0.2

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


class ProviderSettingsError(ValueError):
    """Raised when provider settings cannot be safely used."""


@dataclass(frozen=True)
class ProviderSettings:
    """A safe provider snapshot that contains no credential value."""

    enabled: bool = False
    endpoint: str | None = None
    model: str | None = None
    api_key_env: str = "REPLY_PROVIDER_API_KEY"
    api_key_configured: bool = False
    allowed_hosts: tuple[str, ...] = ()
    require_https: bool = False
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS
    max_tokens: int = DEFAULT_MAX_TOKENS
    temperature: float = DEFAULT_TEMPERATURE

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise ProviderSettingsError("provider enabled state must be boolean.")
        if not isinstance(self.api_key_configured, bool):
            raise ProviderSettingsError("api_key_configured must be boolean.")
        if self.endpoint is not None:
            try:
                validate_provider_endpoint(
                    self.endpoint,
                    allowed_hosts=self.allowed_hosts,
                    allow_loopback=True,
                    require_https=self.require_https,
                )
            except ProviderEndpointError as exc:
                raise ProviderSettingsError(str(exc)) from exc
        if self.enabled and (not self.endpoint or not self.model):
            raise ProviderSettingsError(
                "an enabled provider requires both endpoint and model."
            )
        if self.model is not None and not self.model.strip():
            raise ProviderSettingsError("provider model must not be blank.")
        if not _ENV_NAME_RE.fullmatch(self.api_key_env):
            raise ProviderSettingsError("api_key_env is not a valid environment name.")
        if not MIN_TIMEOUT_SECONDS <= self.timeout_seconds <= MAX_TIMEOUT_SECONDS:
            raise ProviderSettingsError(
                f"timeout_seconds must be between {MIN_TIMEOUT_SECONDS} and "
                f"{MAX_TIMEOUT_SECONDS}."
            )
        if not 1 <= self.max_response_bytes <= MAX_RESPONSE_BYTES:
            raise ProviderSettingsError("max_response_bytes is outside its bounds.")
        if not 1 <= self.max_output_chars <= MAX_OUTPUT_CHARS:
            raise ProviderSettingsError("max_output_chars is outside its bounds.")
        if not 1 <= self.max_tokens <= MAX_GENERATION_TOKENS:
            raise ProviderSettingsError(
                f"max_tokens must be between 1 and {MAX_GENERATION_TOKENS}."
            )
        if not 0 <= self.temperature <= 2:
            raise ProviderSettingsError("temperature must be between 0 and 2.")
        for host in self.allowed_hosts:
            _validate_allowed_host(host)

    @classmethod
    def from_sources(
        cls,
        *,
        overrides: Mapping[str, object] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> ProviderSettings:
        """Resolve canonical overrides over provider environment defaults."""

        explicit = dict(overrides or {})
        values = environ if environ is not None else os.environ

        def resolve(name: str, env_name: str, default: object) -> object:
            if name in explicit:
                return explicit[name]
            return values.get(env_name, default)

        endpoint_value = resolve("endpoint", "REPLY_PROVIDER_ENDPOINT", None)
        endpoint = _optional_text(endpoint_value, "endpoint")
        model = _optional_text(resolve("model", "REPLY_PROVIDER_MODEL", None), "model")
        enabled_value = resolve("enabled", "REPLY_PROVIDER_ENABLED", None)
        if enabled_value is None:
            enabled = endpoint is not None and model is not None
        else:
            enabled = _boolean(enabled_value, "enabled")
        api_key_env = str(
            resolve(
                "api_key_env", "REPLY_PROVIDER_API_KEY_ENV", "REPLY_PROVIDER_API_KEY"
            )
        ).strip()
        api_key = (
            values.get(api_key_env) if _ENV_NAME_RE.fullmatch(api_key_env) else None
        )
        allowed_hosts = _hosts(
            resolve("allowed_hosts", "REPLY_PROVIDER_ALLOWED_HOSTS", "")
        )
        require_https = _boolean(
            resolve("require_https", "REPLY_PROVIDER_REQUIRE_HTTPS", False),
            "require_https",
        )
        try:
            return cls(
                enabled=enabled,
                endpoint=endpoint,
                model=model,
                api_key_env=api_key_env,
                api_key_configured=bool(api_key),
                allowed_hosts=allowed_hosts,
                require_https=require_https,
                timeout_seconds=_number(
                    resolve(
                        "timeout_seconds",
                        "REPLY_PROVIDER_TIMEOUT_SECONDS",
                        DEFAULT_TIMEOUT_SECONDS,
                    ),
                    "timeout_seconds",
                ),
                max_response_bytes=_integer(
                    resolve(
                        "max_response_bytes",
                        "REPLY_PROVIDER_MAX_RESPONSE_BYTES",
                        DEFAULT_MAX_RESPONSE_BYTES,
                    ),
                    "max_response_bytes",
                ),
                max_output_chars=_integer(
                    resolve(
                        "max_output_chars",
                        "REPLY_PROVIDER_MAX_OUTPUT_CHARS",
                        DEFAULT_MAX_OUTPUT_CHARS,
                    ),
                    "max_output_chars",
                ),
                max_tokens=_integer(
                    resolve(
                        "max_tokens", "REPLY_PROVIDER_MAX_TOKENS", DEFAULT_MAX_TOKENS
                    ),
                    "max_tokens",
                ),
                temperature=_number(
                    resolve(
                        "temperature", "REPLY_PROVIDER_TEMPERATURE", DEFAULT_TEMPERATURE
                    ),
                    "temperature",
                ),
            )
        except ProviderSettingsError:
            raise
        except (TypeError, ValueError):
            raise ProviderSettingsError("provider settings are invalid.") from None

    def redacted(self) -> dict[str, Any]:
        """Return settings suitable for an admin view or audit payload."""

        return {
            "enabled": self.enabled,
            "endpoint": self.endpoint,
            "model": self.model,
            "api_key_env": self.api_key_env,
            "api_key_configured": self.api_key_configured,
            "allowed_hosts": list(self.allowed_hosts),
            "require_https": self.require_https,
            "timeout_seconds": self.timeout_seconds,
            "max_response_bytes": self.max_response_bytes,
            "max_output_chars": self.max_output_chars,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
        }

    def __repr__(self) -> str:
        return f"ProviderSettings({self.redacted()!r})"


def _optional_text(value: object, field_name: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ProviderSettingsError(f"{field_name} must be text.")
    candidate = value.strip()
    return candidate or None


def _boolean(value: object, field_name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_VALUES:
            return True
        if normalized in _FALSE_VALUES:
            return False
    raise ProviderSettingsError(f"{field_name} must be boolean.")


def _integer(value: object, field_name: str) -> int:
    if isinstance(value, bool):
        raise ProviderSettingsError(f"{field_name} must be an integer.")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ProviderSettingsError(f"{field_name} must be an integer.") from None


def _number(value: object, field_name: str) -> float:
    if isinstance(value, bool):
        raise ProviderSettingsError(f"{field_name} must be numeric.")
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ProviderSettingsError(f"{field_name} must be numeric.") from None


def _hosts(value: object) -> tuple[str, ...]:
    if value is None or value == "":
        return ()
    values = value.split(",") if isinstance(value, str) else value
    if not isinstance(values, (tuple, list, set, frozenset)):
        raise ProviderSettingsError("allowed_hosts must be a comma-separated list.")
    result: list[str] = []
    for item in values:
        if not isinstance(item, str) or not item.strip():
            raise ProviderSettingsError("allowed_hosts contains an invalid host.")
        host = item.strip().lower().rstrip(".")
        _validate_allowed_host(host)
        result.append(host)
    return tuple(dict.fromkeys(result))


def _validate_allowed_host(host: object) -> None:
    if (
        not isinstance(host, str)
        or not host
        or any(character.isspace() or ord(character) < 32 for character in host)
    ):
        raise ProviderSettingsError("allowed_hosts contains an invalid host.")
    if "*" in host or "/" in host or urlsplit(f"//{host}").hostname != host:
        raise ProviderSettingsError("allowed_hosts must contain exact hostnames.")
