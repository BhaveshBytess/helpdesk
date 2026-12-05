import os
from pathlib import Path

import pytest

from scripts.install import (
    InstallationError,
    apply_migrations,
    bootstrap_admin_account,
    initialize_database,
    make_config,
    prepare_runtime,
    resolve_admin_credentials,
    sync_dependencies,
)


def test_make_config_anchors_relative_paths_at_project_root(tmp_path: Path) -> None:
    config = make_config(project_root=tmp_path, database_path=Path("state/app.db"))

    assert config.project_root == tmp_path
    assert config.database_path == tmp_path / "state" / "app.db"
    assert config.dataset_path == tmp_path / "data" / "tickets.jsonl"


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "example.test"])
def test_config_rejects_non_loopback_hosts(tmp_path: Path, host: str) -> None:
    with pytest.raises(InstallationError, match="localhost"):
        make_config(project_root=tmp_path, host=host)


@pytest.mark.parametrize("port", [0, 65536, -1])
def test_config_rejects_invalid_ports(tmp_path: Path, port: int) -> None:
    with pytest.raises(InstallationError, match="port"):
        make_config(project_root=tmp_path, port=port)


def test_config_rejects_invalid_password_environment_name(tmp_path: Path) -> None:
    with pytest.raises(InstallationError, match="environment variable"):
        make_config(project_root=tmp_path, admin_password_env="password-value")


def test_prepare_runtime_is_idempotent(tmp_path: Path) -> None:
    config = make_config(project_root=tmp_path, database_path=Path("data/app.db"))

    prepare_runtime(config)
    prepare_runtime(config)

    assert config.data_dir.is_dir()
    assert config.runtime_dir.is_dir()
    assert config.database_path.parent.is_dir()


def test_sync_uses_locked_dependencies_without_python_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(project_root=tmp_path)
    calls: list[tuple[list[str], Path]] = []

    def fake_run(command: list[str], *, cwd: Path, check: bool):
        calls.append((command, cwd))
        assert check is False
        return type("Completed", (), {"returncode": 0})()

    monkeypatch.setattr("scripts.install.subprocess.run", fake_run)
    sync_dependencies(config, "uv")

    assert calls == [(["uv", "sync", "--locked", "--no-python-downloads"], tmp_path)]


def test_database_initialization_and_admin_bootstrap_are_idempotent(
    tmp_path: Path,
) -> None:
    project_root = Path(__file__).parents[2]
    config = make_config(
        project_root=project_root,
        data_dir=tmp_path / "data",
        runtime_dir=tmp_path / "runtime",
        database_path=tmp_path / "helpdesk.db",
        dataset_path=project_root / "data" / "tickets.jsonl",
        admin_email="admin@example.com",
    )
    previous_database_url = os.environ.get("HELPDESK_DATABASE_URL")
    try:
        prepare_runtime(config)
        apply_migrations(config)
        assert initialize_database(config) == (0, 5, 600, 0)
        assert initialize_database(config) == (0, 0, 0, 600)
        assert (
            bootstrap_admin_account(config, "admin@example.com", "test-only-password")
            == "admin@example.com"
        )
        assert (
            bootstrap_admin_account(config, "admin@example.com", "test-only-password")
            == "admin@example.com"
        )
    finally:
        if previous_database_url is None:
            os.environ.pop("HELPDESK_DATABASE_URL", None)
        else:
            os.environ["HELPDESK_DATABASE_URL"] = previous_database_url


def test_credentials_can_be_read_from_environment_without_logging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(
        project_root=tmp_path,
        admin_email="admin@example.com",
        admin_password_env="TEST_ADMIN_PASSWORD",
    )
    monkeypatch.setenv("TEST_ADMIN_PASSWORD", "test-only-password")

    assert resolve_admin_credentials(config) == (
        "admin@example.com",
        "test-only-password",
    )


def test_noninteractive_bootstrap_requires_password_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(project_root=tmp_path, admin_email="admin@example.com")
    monkeypatch.delenv("HELPDESK_ADMIN_PASSWORD", raising=False)
    monkeypatch.setattr("scripts.install.sys.stdin.isatty", lambda: False)

    with pytest.raises(InstallationError, match="stdin is not interactive"):
        resolve_admin_credentials(config)
