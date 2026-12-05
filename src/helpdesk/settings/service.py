"""Admin-authorized settings service with parent-owned storage/audit seams.

The service deliberately does not know the application's SQLAlchemy schema.
The parent can provide a repository backed by a migration/model when that
schema is approved.  Until then, reads are environment-backed and writes fail
closed rather than pretending a setting was persisted.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from ..config import AppConfig, ConfigurationError, load_config

ADMIN_ROLE = "admin"
ADMIN_ROLES = frozenset({"admin", "administrator"})

# Credential values and signing secrets are never editable through this seam.
# ``api_key_env`` is safe because it names an environment variable, not its
# contents.
EDITABLE_SETTING_KEYS = frozenset(
    {
        "bind_host",
        "port",
        "database_url",
        "cookie_secure",
        "enable_hsts",
        "trusted_proxy_ips",
        "max_request_body_bytes",
        "provider.enabled",
        "provider.endpoint",
        "provider.model",
        "provider.api_key_env",
        "provider.allowed_hosts",
        "provider.require_https",
        "provider.timeout_seconds",
        "provider.max_response_bytes",
        "provider.max_output_chars",
        "provider.max_tokens",
        "provider.temperature",
    }
)
_SENSITIVE_SETTING_KEYS = frozenset(
    {"csrf_secret", "provider.api_key", "provider.api_key_value"}
)


@dataclass(frozen=True)
class SettingsActor:
    """Trusted identity supplied by the authenticated parent route."""

    reference: str
    role: str


class SettingsRepository(Protocol):
    """Parent-owned persistence adapter for non-secret canonical overrides."""

    def load(self) -> Mapping[str, object]: ...

    def save(self, values: Mapping[str, object]) -> None: ...


class SettingsAuditSink(Protocol):
    """Parent-owned audit adapter; values must be redacted before recording."""

    def record_settings_change(
        self,
        *,
        actor: SettingsActor,
        changed_keys: tuple[str, ...],
    ) -> None: ...


class SettingsPersistenceRequired(RuntimeError):
    """Raised when a write is requested without a parent persistence adapter."""


class SettingsAuthorizationError(PermissionError):
    """Raised when a non-administrator attempts to read or write settings."""


class SettingsService:
    """Read safe settings and validate administrator changes."""

    def __init__(
        self,
        *,
        repository: SettingsRepository | None = None,
        audit_sink: SettingsAuditSink | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.repository = repository
        self.audit_sink = audit_sink
        self.environ = environ

    def snapshot(self, *, actor: SettingsActor) -> AppConfig:
        self._require_admin(actor)
        return self._load()

    def redacted_snapshot(self, *, actor: SettingsActor) -> dict[str, object]:
        """Return a safe representation for an administrator-only view."""

        return self.snapshot(actor=actor).redacted()

    def update(
        self,
        *,
        actor: SettingsActor,
        changes: Mapping[str, object],
    ) -> AppConfig:
        """Validate and persist safe changes, then emit an audit event.

        The repository is expected to make its save and audit adapter call
        transactional.  Audit data includes changed key names only; no
        setting values or credentials are passed to the sink.
        """

        self._require_admin(actor)
        normalized = dict(changes)
        self._validate_keys(normalized)
        if self.repository is None:
            raise SettingsPersistenceRequired(
                "settings persistence must be supplied by the parent application."
            )
        current = dict(self.repository.load())
        merged = {**current, **normalized}
        candidate = load_config(persisted=merged, environ=self.environ)
        transactional_save = getattr(self.repository, "save_with_audit", None)
        if callable(transactional_save) and self.audit_sink is self.repository:
            transactional_save(
                merged,
                actor=actor,
                changed_keys=tuple(sorted(normalized)),
            )
        else:
            self.repository.save(merged)
        if self.audit_sink is not None and not (
            callable(transactional_save) and self.audit_sink is self.repository
        ):
            self.audit_sink.record_settings_change(
                actor=actor,
                changed_keys=tuple(sorted(normalized)),
            )
        return candidate

    def _load(self) -> AppConfig:
        persisted = self.repository.load() if self.repository is not None else None
        return load_config(persisted=persisted, environ=self.environ)

    @staticmethod
    def _require_admin(actor: SettingsActor) -> None:
        if not isinstance(actor, SettingsActor) or actor.role not in ADMIN_ROLES:
            raise SettingsAuthorizationError("administrator access is required.")
        if not actor.reference.strip():
            raise SettingsAuthorizationError("trusted actor identity is required.")

    @staticmethod
    def _validate_keys(changes: Mapping[str, object]) -> None:
        sensitive = set(changes).intersection(_SENSITIVE_SETTING_KEYS)
        if sensitive:
            raise ConfigurationError(
                "credential and signing-secret values are not editable."
            )
        unknown = set(changes).difference(EDITABLE_SETTING_KEYS)
        if unknown:
            raise ConfigurationError(
                f"unsupported settings: {', '.join(sorted(unknown))}."
            )
