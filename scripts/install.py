"""Reproducible local installation, initialization, and startup launcher.

Run from the repository root with the project's locked environment:

    uv run --python 3.12 --no-python-downloads --locked \
        python scripts/install.py --admin-email admin@example.com

The password is read from ``HELPDESK_ADMIN_PASSWORD`` (or the variable named
by ``--admin-password-env``).  When that variable is absent on an interactive
terminal, the launcher prompts without echoing the password.  Passwords are
never accepted as command-line arguments or written by this module.

The launcher only installs Python dependencies from ``uv.lock``.  It does not
install Python, Docker, a database server, or model weights.  It uses the
existing SQLite database, Alembic migrations, queue/routing/sample seeders,
and authentication bootstrap operation.
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
PYTHON_VERSION = (3, 12)
PASSWORD_ENV_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class InstallationError(RuntimeError):
    """Raised when installation or local initialization cannot proceed."""


@dataclass(frozen=True)
class InstallConfig:
    """Validated paths and local-server settings for one launcher invocation."""

    project_root: Path
    data_dir: Path
    runtime_dir: Path
    database_path: Path
    dataset_path: Path
    host: str = "127.0.0.1"
    port: int = 8000
    admin_email: str | None = None
    admin_password_env: str = "HELPDESK_ADMIN_PASSWORD"

    def __post_init__(self) -> None:
        if self.host.casefold() not in LOOPBACK_HOSTS:
            raise InstallationError(
                "the launcher only serves localhost; use 127.0.0.1, localhost, or ::1"
            )
        if not 1 <= self.port <= 65535:
            raise InstallationError("port must be between 1 and 65535")
        if not PASSWORD_ENV_PATTERN.fullmatch(self.admin_password_env):
            raise InstallationError(
                "admin password environment variable has an invalid name"
            )


@dataclass(frozen=True)
class InitializationResult:
    """Counts from repeat-safe database initialization."""

    queues_inserted: int
    rules_inserted: int
    samples_inserted: int
    samples_skipped: int
    admin_email: str


def _resolve_path(project_root: Path, value: Path) -> Path:
    path = value.expanduser()
    return path if path.is_absolute() else project_root / path


def make_config(
    *,
    project_root: Path,
    data_dir: Path | None = None,
    runtime_dir: Path | None = None,
    database_path: Path | None = None,
    dataset_path: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8000,
    admin_email: str | None = None,
    admin_password_env: str = "HELPDESK_ADMIN_PASSWORD",
) -> InstallConfig:
    """Build a configuration with relative paths anchored at the repository."""

    root = project_root.expanduser().resolve()
    data = _resolve_path(root, data_dir or Path("data"))
    default_database = (
        database_path if database_path is not None else data / "helpdesk.db"
    )
    return InstallConfig(
        project_root=root,
        data_dir=data,
        runtime_dir=_resolve_path(root, runtime_dir or Path(".runtime")),
        database_path=_resolve_path(root, default_database),
        dataset_path=_resolve_path(
            root, dataset_path or Path("data") / "tickets.jsonl"
        ),
        host=host,
        port=port,
        admin_email=admin_email,
        admin_password_env=admin_password_env,
    )


def find_uv() -> str:
    """Return the uv executable or raise an actionable prerequisite error."""

    executable = shutil.which("uv")
    if executable is None:
        raise InstallationError(
            "uv is required but was not found on PATH; install uv separately and "
            "rerun this launcher"
        )
    return executable


def check_prerequisites(config: InstallConfig) -> str:
    """Check repository, interpreter, lockfile, and uv prerequisites."""

    if sys.version_info[:2] != PYTHON_VERSION:
        version = f"{sys.version_info.major}.{sys.version_info.minor}"
        raise InstallationError(
            f"Python 3.12 is required (running {version}); run this script with "
            "`uv run --python 3.12 --no-python-downloads --locked ...`"
        )
    required_files = ("pyproject.toml", "uv.lock", "alembic.ini")
    missing = [
        name for name in required_files if not (config.project_root / name).is_file()
    ]
    if missing:
        raise InstallationError(
            f"project root is missing required files: {', '.join(missing)}"
        )
    if not config.dataset_path.is_file():
        raise InstallationError(f"sample corpus was not found: {config.dataset_path}")
    return find_uv()


def sync_dependencies(config: InstallConfig, uv_executable: str | None = None) -> None:
    """Install the locked project/dev environment without installing Python."""

    uv = uv_executable or find_uv()
    command = [uv, "sync", "--locked", "--no-python-downloads"]
    completed = subprocess.run(command, cwd=config.project_root, check=False)
    if completed.returncode:
        raise InstallationError(
            f"uv dependency synchronization failed with exit code "
            f"{completed.returncode}"
        )


def prepare_runtime(config: InstallConfig) -> None:
    """Create required local directories without deleting or replacing data."""

    for directory in (
        config.data_dir,
        config.runtime_dir,
        config.database_path.parent,
    ):
        directory.mkdir(parents=True, exist_ok=True)


def configure_database(config: InstallConfig) -> str:
    """Point application and Alembic database resolution at the local SQLite DB."""

    from helpdesk.db import database_url

    url = database_url(config.database_path)
    os.environ["HELPDESK_DATABASE_URL"] = url
    return url


def apply_migrations(config: InstallConfig) -> None:
    """Upgrade the configured SQLite database to the current Alembic head."""

    from alembic.config import Config

    from alembic import command

    url = configure_database(config)
    alembic_config = Config(str(config.project_root / "alembic.ini"))
    alembic_config.set_main_option("sqlalchemy.url", url)
    try:
        command.upgrade(alembic_config, "head")
    except Exception as exc:
        raise InstallationError(f"Alembic migration failed: {exc}") from exc


def initialize_database(config: InstallConfig) -> tuple[int, int, int, int]:
    """Seed queues, routing rules, and the canonical sample corpus idempotently."""

    from helpdesk import db, routing, seed

    engine = db.create_db_engine(config.database_path)
    factory = db.create_session_factory(engine)
    try:
        queues_inserted = seed.initialize_queues(factory)
        rules_inserted = routing.initialize_routing_rules(factory)
        samples_inserted, samples_skipped = seed.load_samples(
            factory, config.dataset_path
        )
        return queues_inserted, rules_inserted, samples_inserted, samples_skipped
    except Exception as exc:
        raise InstallationError(f"database initialization failed: {exc}") from exc
    finally:
        engine.dispose()


def resolve_admin_credentials(
    config: InstallConfig,
    *,
    password_reader: Callable[[str], str] | None = None,
) -> tuple[str, str]:
    """Resolve credentials without accepting a password on the command line."""

    email = (config.admin_email or os.getenv("HELPDESK_ADMIN_EMAIL") or "").strip()
    if not email:
        raise InstallationError(
            "an administrator email is required; pass --admin-email or set "
            "HELPDESK_ADMIN_EMAIL"
        )

    password = os.getenv(config.admin_password_env)
    if password is None:
        if not sys.stdin.isatty():
            raise InstallationError(
                f"{config.admin_password_env} is unset and stdin is not interactive; "
                "set it for non-interactive installation"
            )
        reader = password_reader or getpass.getpass
        password = reader("Administrator password: ")
    if not password:
        raise InstallationError("administrator password must not be empty")
    return email, password


def bootstrap_admin_account(config: InstallConfig, email: str, password: str) -> str:
    """Create or verify the administrator through the existing auth bootstrap."""

    from helpdesk import db
    from helpdesk.auth.bootstrap import bootstrap_admin

    engine = db.create_db_engine(config.database_path)
    factory = db.create_session_factory(engine)
    try:
        account = bootstrap_admin(factory, email, password)
        return account.email
    except Exception as exc:
        raise InstallationError(f"administrator bootstrap failed: {exc}") from exc
    finally:
        engine.dispose()


def start_server(config: InstallConfig) -> None:
    """Start the application on a loopback interface with the selected port."""

    import uvicorn

    from helpdesk.config import load_config

    trusted_proxy_ips = load_config().security.trusted_proxy_ips
    # Uvicorn otherwise enables proxy headers and trusts loopback by default.
    # That default lets a direct local client replace the peer address seen by
    # application rate limiting. Keep both layers disabled unless the same
    # explicit, validated proxy list is configured.
    uvicorn.run(
        "helpdesk.app:app",
        app_dir=str(config.project_root / "src"),
        host=config.host,
        port=config.port,
        reload=False,
        proxy_headers=bool(trusted_proxy_ips),
        forwarded_allow_ips=",".join(trusted_proxy_ips),
    )


def run_installation(
    config: InstallConfig,
    *,
    sync: bool = True,
    start: bool = True,
    password_reader: Callable[[str], str] | None = None,
) -> InitializationResult:
    """Perform installation, migration, idempotent initialization, and startup."""

    uv_executable = check_prerequisites(config)
    if sync:
        sync_dependencies(config, uv_executable)
    prepare_runtime(config)
    email, password = resolve_admin_credentials(config, password_reader=password_reader)
    apply_migrations(config)
    queues, rules, samples, skipped = initialize_database(config)
    admin_email = bootstrap_admin_account(config, email, password)
    result = InitializationResult(queues, rules, samples, skipped, admin_email)
    if start:
        start_server(config)
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--runtime-dir", type=Path)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("HELPDESK_PORT", "8000")),
    )
    parser.add_argument("--admin-email", default=os.getenv("HELPDESK_ADMIN_EMAIL"))
    parser.add_argument(
        "--admin-password-env",
        default="HELPDESK_ADMIN_PASSWORD",
        help="environment variable read for the password; never a password value",
    )
    parser.add_argument(
        "--no-start",
        action="store_true",
        help="initialize the database and exit without starting uvicorn",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, execute the launcher, and return a process exit code."""

    parser = _parser()
    args = parser.parse_args(argv)
    root = (args.project_root or Path(__file__).resolve().parents[1]).resolve()
    data_dir = args.data_dir or Path("data")
    config = make_config(
        project_root=root,
        data_dir=data_dir,
        runtime_dir=args.runtime_dir,
        database_path=args.database,
        dataset_path=args.dataset,
        host=args.host,
        port=args.port,
        admin_email=args.admin_email,
        admin_password_env=args.admin_password_env,
    )
    try:
        result = run_installation(config, start=not args.no_start)
    except InstallationError as exc:
        parser.error(str(exc))
    print(
        f"initialized queues={result.queues_inserted} rules={result.rules_inserted} "
        f"samples={result.samples_inserted} skipped={result.samples_skipped}; "
        f"administrator={result.admin_email}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
