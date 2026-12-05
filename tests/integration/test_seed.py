from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from helpdesk import seed
from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import Message, MessageType, Prediction, Queue, Ticket
from scripts.validate_dataset import DatasetValidationError


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(tmp_path / "seed.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    seed.initialize_queues(factory)
    yield factory
    engine.dispose()


def count_rows(factory, model) -> int:
    with session_scope(factory) as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


def test_fresh_load_matches_corpus_and_creates_no_predictions(db) -> None:
    inserted, skipped = seed.load_samples(db)

    assert (inserted, skipped) == (600, 0)
    assert count_rows(db, Ticket) == 600
    assert count_rows(db, Message) == 600
    assert count_rows(db, Prediction) == 0

    with session_scope(db) as session:
        category_counts = dict(
            session.execute(
                select(Ticket.category, func.count(Ticket.id)).group_by(Ticket.category)
            ).all()
        )
        assert {
            str(category.value): count for category, count in category_counts.items()
        } == {
            "billing": 120,
            "technical": 120,
            "security": 120,
            "account": 120,
            "other": 120,
        }

        sample = session.scalar(select(Ticket).where(Ticket.sample_ref == "EN-0001"))
        message = session.scalar(select(Message).where(Message.ticket_id == sample.id))
        assert sample is not None
        assert sample.source.value == "sample"
        assert sample.customer_email == "en-0001@example.com"
        assert sample.queue.slug == "billing"
        assert sample.status.value == "open"
        assert message.message_type is MessageType.CUSTOMER
        assert message.body


def test_repeated_load_skips_samples_and_preserves_modifications(db) -> None:
    assert seed.load_samples(db) == (600, 0)
    with session_scope(db) as session:
        sample = session.scalar(select(Ticket).where(Ticket.sample_ref == "EN-0001"))
        sample.subject = "Agent-modified subject"

    assert seed.load_samples(db) == (0, 600)
    assert count_rows(db, Ticket) == 600
    assert count_rows(db, Message) == 600
    with session_scope(db) as session:
        sample = session.scalar(select(Ticket).where(Ticket.sample_ref == "EN-0001"))
        assert sample.subject == "Agent-modified subject"


def test_existing_user_ticket_survives_sample_load(db) -> None:
    with session_scope(db) as session:
        queue = session.scalar(select(Queue).where(Queue.slug == "triage"))
        session.add(
            Ticket(
                ticket_number="HD-USER0000000001",
                customer_name="Real user",
                customer_email="user@example.com",
                subject="User ticket",
                source="web",
                queue_id=queue.id,
            )
        )

    assert seed.load_samples(db) == (600, 0)
    with session_scope(db) as session:
        assert (
            session.scalar(
                select(func.count()).select_from(Ticket).where(Ticket.source == "web")
            )
            == 1
        )
        assert session.scalar(select(func.count()).select_from(Ticket)) == 601


def test_invalid_corpus_is_rejected_before_inserts(db, tmp_path: Path) -> None:
    invalid = tmp_path / "invalid.jsonl"
    invalid.write_text('{"id":"bad"}\n', encoding="utf-8")

    with pytest.raises(DatasetValidationError):
        seed.load_samples(db, invalid)

    assert count_rows(db, Ticket) == 0
    assert count_rows(db, Message) == 0


@pytest.mark.parametrize("inactive", [False, True])
def test_missing_or_inactive_category_queue_rolls_back(db, inactive: bool) -> None:
    with session_scope(db) as session:
        queue = session.scalar(select(Queue).where(Queue.slug == "billing"))
        if inactive:
            queue.is_active = False
        else:
            session.delete(queue)

    with pytest.raises(seed.SampleSeedError, match="active category queues"):
        seed.load_samples(db)

    assert count_rows(db, Ticket) == 0
    assert count_rows(db, Message) == 0


def test_message_failure_rolls_back_all_sample_tickets(db, monkeypatch) -> None:
    def fail_message(*args, **kwargs):
        raise RuntimeError("message write failed")

    monkeypatch.setattr(seed, "Message", fail_message)
    with pytest.raises(RuntimeError, match="message write failed"):
        seed.load_samples(db)

    assert count_rows(db, Ticket) == 0
    assert count_rows(db, Message) == 0


def test_queue_initialization_is_idempotent(tmp_path: Path) -> None:
    engine = create_db_engine(tmp_path / "queues.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    try:
        assert seed.initialize_queues(factory) == 6
        assert seed.initialize_queues(factory) == 0
        assert count_rows(factory, Queue) == 6
    finally:
        engine.dispose()
