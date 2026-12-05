import importlib.util
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from alembic import command
from helpdesk.db import create_db_engine
from helpdesk.models import Base

ROOT = Path(__file__).parents[2]
MIGRATION_PATH = (
    ROOT / "alembic" / "versions" / "fde22b116636_create_helpdesk_persistence_schema.py"
)


def migration_module():
    spec = importlib.util.spec_from_file_location("initial_migration", MIGRATION_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def alembic_config(database_path: Path) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{database_path.as_posix()}")
    return config


def test_initial_migration_seeds_six_queues_and_matches_models(tmp_path) -> None:
    database_path = tmp_path / "fresh.sqlite"
    config = alembic_config(database_path)

    command.upgrade(config, "head")

    engine = create_db_engine(database_path)
    try:
        with engine.connect() as connection:
            assert {
                "alembic_version",
                "queues",
                "tickets",
                "messages",
                "predictions",
                "routing_rules",
                "corrections",
            } <= set(inspect(connection).get_table_names())
            assert connection.scalar(text("SELECT COUNT(*) FROM queues")) == 6
            assert connection.scalar(text("SELECT COUNT(*) FROM tickets")) == 0
            assert connection.scalar(text("PRAGMA foreign_keys")) == 1
            differences = compare_metadata(
                MigrationContext.configure(connection), Base.metadata
            )
            assert differences == []
    finally:
        engine.dispose()


def test_default_queue_seed_is_idempotent(tmp_path) -> None:
    database_path = tmp_path / "idempotent.sqlite"
    config = alembic_config(database_path)
    command.upgrade(config, "head")

    module = migration_module()
    engine = create_db_engine(database_path)
    try:
        with engine.begin() as connection:
            module.seed_default_queues(connection)
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT COUNT(*) FROM queues")) == 6
            assert (
                connection.scalar(text("SELECT COUNT(DISTINCT slug) FROM queues")) == 6
            )
    finally:
        engine.dispose()


def test_initial_migration_downgrades_to_empty_database(tmp_path) -> None:
    database_path = tmp_path / "downgrade.sqlite"
    config = alembic_config(database_path)
    command.upgrade(config, "head")
    command.downgrade(config, "base")

    engine = create_db_engine(database_path)
    try:
        with engine.connect() as connection:
            assert inspect(connection).get_table_names() == ["alembic_version"]
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                is None
            )
    finally:
        engine.dispose()


def test_operational_severity_migration_round_trips_existing_rows(tmp_path) -> None:
    database_path = tmp_path / "existing.sqlite"
    config = alembic_config(database_path)
    command.upgrade(config, "7f1c2e8a4b6d")

    engine = create_db_engine(database_path)
    try:
        with engine.begin() as connection:
            triage_id = connection.scalar(
                text("SELECT id FROM queues WHERE slug = 'triage'")
            )
            connection.execute(
                text(
                    """
                    INSERT INTO tickets (
                        ticket_number, customer_name, customer_email, subject,
                        source, queue_id, status, urgency, created_at, updated_at
                    ) VALUES (
                        'HD-MIGRATION', 'Customer', 'customer@example.com',
                        'Existing ticket', 'sample', :queue_id, 'open',
                        'urgent', '2026-12-03 00:00:00',
                        '2026-12-03 00:00:00'
                    )
                    """
                ),
                {"queue_id": triage_id},
            )
    finally:
        engine.dispose()

    command.downgrade(config, "7f1c2e8a4b6d")
    command.upgrade(config, "head")

    engine = create_db_engine(database_path)
    try:
        with engine.connect() as connection:
            columns = {
                column["name"] for column in inspect(connection).get_columns("tickets")
            }
            assert {
                "operational_priority",
                "operational_priority_provisional",
                "severity_review_status",
            } <= columns
            prediction_columns = {
                column["name"]
                for column in inspect(connection).get_columns("predictions")
            }
            assert "urgency_scores" in prediction_columns
            row = connection.execute(
                text(
                    """
                    SELECT operational_priority,
                           operational_priority_provisional,
                           severity_review_status,
                           first_response_deadline
                    FROM tickets
                    WHERE ticket_number = 'HD-MIGRATION'
                    """
                )
            ).one()
            assert row.operational_priority == "urgent"
            assert bool(row.operational_priority_provisional) is False
            assert row.severity_review_status == "not_required"
            assert row.first_response_deadline is not None
    finally:
        engine.dispose()


def test_qa02_sample_priority_migration_normalizes_reserved_fixtures(tmp_path) -> None:
    database_path = tmp_path / "sample-priority.sqlite"
    config = alembic_config(database_path)
    command.upgrade(config, "d4b02_application_settings")

    engine = create_db_engine(database_path)
    try:
        with engine.begin() as connection:
            queue_id = connection.scalar(
                text("SELECT id FROM queues WHERE slug = 'triage'")
            )
            connection.execute(
                text(
                    """
                    INSERT INTO tickets (
                        ticket_number, customer_name, customer_email, subject,
                        source, sample_ref, queue_id, status, urgency,
                        operational_priority, operational_priority_provisional,
                        severity_review_status, first_response_deadline,
                        created_at, updated_at
                    ) VALUES (
                        'HD-SAMPLE-MIGRATION', 'Synthetic', 'sample@example.com',
                        'Synthetic sample', 'sample', 'SAMPLE-MIGRATION',
                        :queue_id, 'open', 'high', 'normal', 0, 'not_required',
                        '2026-12-04 00:00:00', '2026-12-03 00:00:00',
                        '2026-12-03 00:00:00'
                    )
                    """
                ),
                {"queue_id": queue_id},
            )
    finally:
        engine.dispose()

    command.upgrade(config, "head")

    engine = create_db_engine(database_path)
    try:
        with engine.connect() as connection:
            row = connection.execute(
                text(
                    """
                    SELECT operational_priority,
                           operational_priority_provisional,
                           first_response_deadline
                    FROM tickets
                    WHERE ticket_number = 'HD-SAMPLE-MIGRATION'
                    """
                )
            ).one()
            assert row.operational_priority == "high"
            assert bool(row.operational_priority_provisional) is False
            assert str(row.first_response_deadline).startswith("2026-12-03 04:00")
    finally:
        engine.dispose()
