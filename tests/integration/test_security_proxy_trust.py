from pathlib import Path

import pytest

from scripts.install import make_config, start_server


def test_installer_disables_forwarded_headers_by_default(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("HELPDESK_TRUSTED_PROXY_IPS", raising=False)
    captured: dict[str, object] = {}

    def fake_run(application: str, **options: object) -> None:
        captured.update(options)

    monkeypatch.setattr("uvicorn.run", fake_run)

    start_server(make_config(project_root=tmp_path))

    assert captured["proxy_headers"] is False
    assert captured["forwarded_allow_ips"] == ""


def test_installer_aligns_explicit_proxy_trust_with_uvicorn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(
        "HELPDESK_TRUSTED_PROXY_IPS",
        "127.0.0.1, 192.0.2.10",
    )
    captured: dict[str, object] = {}

    def fake_run(application: str, **options: object) -> None:
        captured.update(options)

    monkeypatch.setattr("uvicorn.run", fake_run)

    start_server(make_config(project_root=tmp_path))

    assert captured["proxy_headers"] is True
    assert captured["forwarded_allow_ips"] == "127.0.0.1,192.0.2.10"
