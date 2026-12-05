from helpdesk.reply_runtime import configured_reply_provider


def test_disabled_persisted_provider_does_not_construct_provider(monkeypatch) -> None:
    monkeypatch.setattr(
        "helpdesk.reply_runtime.SqlSettingsStore.load",
        lambda self: {
            "provider.enabled": False,
            "provider.endpoint": "http://localhost:9000/v1",
            "provider.model": "local-model",
        },
    )
    monkeypatch.setenv("REPLY_PROVIDER_ENDPOINT", "http://localhost:9000/v1")
    monkeypatch.setenv("REPLY_PROVIDER_MODEL", "env-model")

    provider, reason = configured_reply_provider()

    assert provider is None
    assert reason == "Reply provider is disabled."
