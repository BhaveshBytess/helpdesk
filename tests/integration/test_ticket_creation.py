from unittest.mock import patch

import pytest
from sqlalchemy import func, select

from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import IntakeSource, Message, MessageType, Queue, Ticket
from helpdesk.tickets import (
    TicketCreateInput,
    TicketCreationService,
    TriageQueueUnavailableError,
)


@pytest.fixture
def db(tmp_path):
    engine = create_db_engine(tmp_path / "tickets.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        session.add(Queue(slug="triage", name="Triage"))
    yield factory
    engine.dispose()


def intake(**overrides):
    values = {
        "customer_name": "মীরা शर्मा",
        "customer_email": "meera@example.com",
        "subject": "सहायता चाहिए",
        "body": "বাংলা line\nहिंदी line\nEnglish line",
        "source": IntakeSource.WEB,
    }
    values.update(overrides)
    return TicketCreateInput.model_validate(values)


def test_creates_open_unclassified_ticket_and_customer_message(db):
    result = TicketCreationService(db).create(intake())

    with session_scope(db) as session:
        ticket = session.get(Ticket, result.ticket_id)
        message = session.scalar(select(Message).where(Message.ticket_id == ticket.id))
        assert ticket.ticket_number == result.ticket_number
        assert ticket.ticket_number.startswith("HD-")
        assert len(ticket.ticket_number) == 19
        assert ticket.status.value == "open"
        assert ticket.queue.slug == "triage"
        assert all(
            value is None
            for value in (
                ticket.language,
                ticket.language_form,
                ticket.script,
                ticket.category,
                ticket.urgency,
            )
        )
        assert message.message_type is MessageType.CUSTOMER
        assert message.author == "meera@example.com"
        assert message.body == "বাংলা line\nहिंदी line\nEnglish line"
        assert not ticket.predictions


def test_missing_or_inactive_triage_fails_clearly(db):
    with session_scope(db) as session:
        session.query(Queue).delete()
    with pytest.raises(TriageQueueUnavailableError, match="active triage"):
        TicketCreationService(db).create(intake())

    with session_scope(db) as session:
        session.add(Queue(slug="triage", name="Triage", is_active=False))
    with pytest.raises(TriageQueueUnavailableError, match="inactive"):
        TicketCreationService(db).create(intake())


def test_message_failure_rolls_back_ticket(db, monkeypatch):
    service = TicketCreationService(db)

    def fail_message(*args, **kwargs):
        raise RuntimeError("message write failed")

    monkeypatch.setattr(service, "_create_message", fail_message, raising=False)
    with pytest.raises(RuntimeError, match="message write failed"):
        service.create(intake())

    with session_scope(db) as session:
        assert session.scalar(select(func.count()).select_from(Ticket)) == 0
        assert session.scalar(select(func.count()).select_from(Message)) == 0


def test_ticket_number_collision_retries_with_new_number(db):
    with session_scope(db) as session:
        queue = session.scalar(select(Queue).where(Queue.slug == "triage"))
        session.add(
            Ticket(
                ticket_number="HD-AAAAAAAAAAAAAAAA",
                customer_name="Existing",
                customer_email="existing@example.com",
                subject="Existing",
                source=IntakeSource.WEB,
                queue_id=queue.id,
            )
        )

    with patch(
        "helpdesk.tickets.service.secrets.token_hex",
        side_effect=["aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"],
    ):
        result = TicketCreationService(db).create(intake())

    assert result.ticket_number == "HD-BBBBBBBBBBBBBBBB"
