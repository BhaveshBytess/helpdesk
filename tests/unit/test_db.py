from datetime import timezone

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError, StatementError

from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import (
    Category,
    Correction,
    IntakeSource,
    Language,
    LanguageForm,
    Message,
    MessageType,
    Prediction,
    Queue,
    Script,
    Ticket,
    Urgency,
)


@pytest.fixture
def db(tmp_path):
    engine = create_db_engine(tmp_path / "test.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    yield engine, factory
    engine.dispose()


def queue_and_ticket(session):
    queue = Queue(slug="triage", name="Triage")
    session.add(queue)
    session.flush()
    ticket = Ticket(
        ticket_number="HD-1",
        customer_name="A",
        customer_email="a@example.com",
        subject="Question",
        source=IntakeSource.WEB,
        queue_id=queue.id,
    )
    session.add(ticket)
    session.flush()
    return queue, ticket


def test_schema_and_foreign_keys_are_enabled_on_each_connection(db) -> None:
    engine, factory = db
    with engine.connect() as connection:
        assert {"queues", "tickets", "messages"} <= set(
            inspect(connection).get_table_names()
        )
    with engine.connect() as connection:
        assert connection.scalar(text("PRAGMA foreign_keys")) == 1
    with pytest.raises(IntegrityError):
        with session_scope(factory) as session:
            session.add(
                Message(
                    ticket_id=999,
                    message_type=MessageType.CUSTOMER,
                    author="a",
                    body="orphan",
                )
            )
            session.flush()


def test_duplicate_ticket_number_and_nullable_sample_ref(db) -> None:
    _, factory = db
    with session_scope(factory) as session:
        queue = Queue(slug="triage", name="Triage")
        session.add(queue)
        session.flush()
        session.add(
            Ticket(
                ticket_number="HD-1",
                customer_name="A",
                customer_email="a@example.com",
                subject="Question",
                source=IntakeSource.WEB,
                queue_id=queue.id,
            )
        )
    with session_scope(factory) as session:
        queue = session.query(Queue).one()
        session.add(
            Ticket(
                ticket_number="HD-1",
                customer_name="B",
                customer_email="b@example.com",
                subject="Duplicate",
                source=IntakeSource.WEB,
                queue_id=queue.id,
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()

    with session_scope(factory) as session:
        queue = session.query(Queue).one()
        for number in ("HD-2", "HD-3"):
            session.add(
                Ticket(
                    ticket_number=number,
                    customer_name="C",
                    customer_email="c@example.com",
                    subject="Samples",
                    source=IntakeSource.SAMPLE,
                    queue_id=queue.id,
                    sample_ref=None,
                )
            )


def test_duplicate_queue_slug_and_non_null_sample_ref_are_rejected(db) -> None:
    _, factory = db
    with session_scope(factory) as session:
        session.add(Queue(slug="triage", name="Triage"))

    with pytest.raises(IntegrityError):
        with session_scope(factory) as session:
            session.add(Queue(slug="triage", name="Another Triage"))
            session.flush()

    with session_scope(factory) as session:
        queue = session.query(Queue).one()
        session.add(
            Ticket(
                ticket_number="HD-10",
                customer_name="C",
                customer_email="c@example.com",
                subject="Sample",
                source=IntakeSource.SAMPLE,
                queue_id=queue.id,
                sample_ref="sample-1",
            )
        )

    with pytest.raises(IntegrityError):
        with session_scope(factory) as session:
            queue = session.query(Queue).one()
            session.add(
                Ticket(
                    ticket_number="HD-12",
                    customer_name="D",
                    customer_email="d@example.com",
                    subject="Sample",
                    source=IntakeSource.SAMPLE,
                    queue_id=queue.id,
                    sample_ref="sample-1",
                )
            )
            session.flush()


def test_invalid_enum_and_confidence_values_are_rejected(db) -> None:
    _, factory = db
    with pytest.raises((IntegrityError, LookupError, ValueError, StatementError)):
        with session_scope(factory) as session:
            queue, ticket = queue_and_ticket(session)
            session.add(
                Ticket(
                    ticket_number="HD-2",
                    customer_name="B",
                    customer_email="b@example.com",
                    subject="Bad",
                    source="not-valid",  # type: ignore[arg-type]
                    queue_id=queue.id,
                )
            )
            session.flush()

    with pytest.raises(IntegrityError):
        with session_scope(factory) as session:
            queue, ticket = queue_and_ticket(session)
            session.add(
                Prediction(
                    ticket_id=ticket.id,
                    language=Language.EN,
                    language_form=LanguageForm.ENGLISH,
                    script=Script.LATIN,
                    category=Category.OTHER,
                    urgency=Urgency.NORMAL,
                    language_confidence=1.01,
                    category_confidence=0.5,
                    urgency_confidence=0.5,
                    model_version="test",
                )
            )
            session.flush()


def test_unclassified_ticket_message_prediction_correction_and_utc(db) -> None:
    _, factory = db
    with session_scope(factory) as session:
        queue, ticket = queue_and_ticket(session)
        assert ticket.language is None
        assert ticket.category is None
        assert ticket.urgency is None
        message = Message(
            ticket_id=ticket.id,
            message_type=MessageType.CUSTOMER,
            author=ticket.customer_email,
            body="Hello",
        )
        prediction = Prediction(
            ticket_id=ticket.id,
            language=Language.EN,
            language_form=LanguageForm.ENGLISH,
            script=Script.LATIN,
            category=Category.OTHER,
            urgency=Urgency.NORMAL,
            language_confidence=0.9,
            category_confidence=0.7,
            urgency_confidence=0.6,
            model_version="test",
        )
        correction = Correction(
            ticket_id=ticket.id,
            actor="agent",
            previous_values={"category": None},
            corrected_values={"category": "technical"},
            reason="review",
        )
        session.add_all([message, prediction, correction])
        session.flush()
        assert message.created_at.tzinfo == timezone.utc
        assert prediction.created_at.tzinfo == timezone.utc
        assert correction.created_at.tzinfo == timezone.utc


def test_deleting_ticket_cannot_delete_audit_evidence(db) -> None:
    _, factory = db
    with session_scope(factory) as session:
        _, ticket = queue_and_ticket(session)
        session.add_all(
            [
                Message(
                    ticket_id=ticket.id,
                    message_type=MessageType.CUSTOMER,
                    author="customer",
                    body="Evidence",
                ),
                Prediction(
                    ticket_id=ticket.id,
                    language=Language.EN,
                    language_form=LanguageForm.ENGLISH,
                    script=Script.LATIN,
                    category=Category.OTHER,
                    urgency=Urgency.NORMAL,
                    language_confidence=0.5,
                    category_confidence=0.5,
                    urgency_confidence=0.5,
                    model_version="test",
                ),
                Correction(
                    ticket_id=ticket.id,
                    actor="agent",
                    previous_values={"category": None},
                    corrected_values={"category": "other"},
                    reason="test",
                ),
            ]
        )
        session.flush()
        ticket_id = ticket.id

    with pytest.raises(IntegrityError):
        with session_scope(factory) as session:
            session.delete(session.get(Ticket, ticket_id))
            session.flush()


def test_status_enum_is_database_checked(db) -> None:
    engine, _ = db
    with engine.connect() as connection:
        connection.exec_driver_sql(
            "INSERT INTO queues (slug, name, is_active) VALUES ('x', 'X', 1)"
        )
        queue_id = connection.exec_driver_sql(
            "SELECT id FROM queues WHERE slug='x'"
        ).scalar_one()
        with pytest.raises(IntegrityError):
            connection.exec_driver_sql(
                "INSERT INTO tickets "
                "(ticket_number, customer_name, customer_email, subject, "
                "source, queue_id, status, urgency, "
                "created_at, updated_at) "
                "VALUES ('X-1', 'A', 'a@e', 'X', 'web', ?, 'invalid', 'normal', "
                "'2026-01-01 00:00:00', '2026-01-01 00:00:00')",
                (queue_id,),
            )
