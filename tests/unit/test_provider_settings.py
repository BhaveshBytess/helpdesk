from dataclasses import dataclass, field

import pytest

from helpdesk.provider_settings import (
    MAX_GENERATION_TOKENS,
    MAX_OUTPUT_CHARS,
    MAX_RESPONSE_BYTES,
    MAX_TIMEOUT_SECONDS,
    MIN_TIMEOUT_SECONDS,
    ProviderSettings,
    ProviderSettingsError,
)
from helpdesk.settings.service import (
    SettingsActor,
    SettingsAuthorizationError,
    SettingsPersistenceRequired,
    SettingsService,
)


def test_provider_is_disabled_without_explicit_endpoint_and_model() -> None:
    settings = ProviderSettings.from_sources(environ={})

    assert settings.enabled is False
    assert settings.endpoint is None
    assert settings.model is None


def test_provider_settings_use_exact_endpoint_policy_and_redact_credentials() -> None:
    settings = ProviderSettings.from_sources(
        environ={
            "REPLY_PROVIDER_ENABLED": "true",
            "REPLY_PROVIDER_ENDPOINT": "https://provider.example/v1",
            "REPLY_PROVIDER_MODEL": "support-model",
            "REPLY_PROVIDER_ALLOWED_HOSTS": "provider.example",
            "REPLY_PROVIDER_REQUIRE_HTTPS": "true",
            "REPLY_PROVIDER_API_KEY": "raw-secret",
        }
    )

    assert settings.enabled is True
    assert settings.api_key_configured is True
    assert "raw-secret" not in repr(settings)
    assert "raw-secret" not in str(settings.redacted())


@pytest.mark.parametrize(
    "environment",
    [
        {
            "REPLY_PROVIDER_ENABLED": "true",
            "REPLY_PROVIDER_ENDPOINT": "https://not-allowed.example/v1",
            "REPLY_PROVIDER_MODEL": "support-model",
        },
        {
            "REPLY_PROVIDER_ENABLED": "true",
            "REPLY_PROVIDER_ENDPOINT": "http://localhost:9000/v1?key=secret",
            "REPLY_PROVIDER_MODEL": "support-model",
        },
        {
            "REPLY_PROVIDER_ENABLED": "true",
            "REPLY_PROVIDER_ENDPOINT": "http://localhost:9000/v1",
        },
    ],
)
def test_provider_settings_reject_unsafe_or_incomplete_enabled_config(
    environment,
) -> None:
    with pytest.raises(ProviderSettingsError):
        ProviderSettings.from_sources(environ=environment)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("timeout_seconds", MIN_TIMEOUT_SECONDS - 0.01),
        ("timeout_seconds", MAX_TIMEOUT_SECONDS + 0.01),
        ("max_response_bytes", MAX_RESPONSE_BYTES + 1),
        ("max_output_chars", MAX_OUTPUT_CHARS + 1),
        ("max_tokens", MAX_GENERATION_TOKENS + 1),
        ("temperature", 2.01),
    ],
)
def test_provider_generation_and_transport_bounds_are_enforced(name, value) -> None:
    with pytest.raises(ProviderSettingsError):
        ProviderSettings.from_sources(
            overrides={
                "enabled": True,
                "endpoint": "http://localhost:9000/v1",
                "model": "support-model",
                name: value,
            },
            environ={},
        )


@dataclass
class FakeRepository:
    values: dict[str, object] = field(default_factory=dict)
    saved: dict[str, object] | None = None

    def load(self):
        return self.values

    def save(self, values):
        self.saved = dict(values)


@dataclass
class FakeAudit:
    calls: list[tuple[SettingsActor, tuple[str, ...]]] = field(default_factory=list)

    def record_settings_change(self, *, actor, changed_keys):
        self.calls.append((actor, changed_keys))


def test_settings_service_is_admin_only_and_audits_key_names_only() -> None:
    repository = FakeRepository()
    audit = FakeAudit()
    service = SettingsService(repository=repository, audit_sink=audit, environ={})
    actor = SettingsActor(reference="user:7", role="admin")

    updated = service.update(
        actor=actor,
        changes={
            "provider.enabled": True,
            "provider.endpoint": "http://localhost:9000/v1",
            "provider.model": "support-model",
        },
    )

    assert updated.provider is not None
    assert updated.provider.enabled is True
    assert repository.saved == {
        "provider.enabled": True,
        "provider.endpoint": "http://localhost:9000/v1",
        "provider.model": "support-model",
    }
    assert audit.calls == [
        (actor, ("provider.enabled", "provider.endpoint", "provider.model"))
    ]

    with pytest.raises(SettingsAuthorizationError):
        service.snapshot(actor=SettingsActor(reference="user:8", role="agent"))

    assert (
        service.snapshot(
            actor=SettingsActor(reference="user:9", role="administrator")
        ).provider
        is not None
    )


def test_settings_service_rejects_credentials_and_requires_parent_storage() -> None:
    service = SettingsService(environ={})
    actor = SettingsActor(reference="user:7", role="admin")

    with pytest.raises(SettingsPersistenceRequired):
        service.update(
            actor=actor,
            changes={"provider.model": "support-model"},
        )
    with pytest.raises(ValueError):
        service.update(actor=actor, changes={"provider.api_key_value": "raw-secret"})
