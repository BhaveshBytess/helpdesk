from collections.abc import Iterator

import pytest

from helpdesk.db import create_db_engine, create_schema, create_session_factory
from helpdesk.settings.persistence import SqlSettingsStore
from helpdesk.settings.service import SettingsActor, SettingsService


@pytest.fixture
def store(tmp_path) -> Iterator[SqlSettingsStore]:
    engine = create_db_engine(tmp_path / "settings.sqlite")
    create_schema(engine)
    yield SqlSettingsStore(create_session_factory(engine))
    engine.dispose()


def test_settings_are_persisted_redacted_and_audited(store: SqlSettingsStore) -> None:
    service = SettingsService(repository=store, audit_sink=store, environ={})
    actor = SettingsActor(reference="user:1", role="admin")

    updated = service.update(
        actor=actor,
        changes={
            "provider.enabled": False,
            "provider.model": "local-test",
            "provider.api_key_env": "TEST_PROVIDER_KEY",
        },
    )

    assert updated.provider is not None
    assert updated.provider.model == "local-test"
    assert store.load()["provider.model"] == "local-test"
    assert "must-not-be-stored" not in str(service.redacted_snapshot(actor=actor))


def test_settings_reject_secret_values_without_persistence(
    store: SqlSettingsStore,
) -> None:
    service = SettingsService(repository=store, audit_sink=store, environ={})
    actor = SettingsActor(reference="user:1", role="admin")

    with pytest.raises(ValueError, match="secret"):
        service.update(
            actor=actor,
            changes={"provider.api_key_value": "must-not-be-stored"},
        )

    assert store.load() == {}
