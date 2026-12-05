from pathlib import Path

import pytest
from sqlalchemy import select

from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.internal_notes import (
    DEVELOPMENT_ACTOR,
    MAX_INTERNAL_NOTE_LENGTH,
    InternalNoteError,
    add_internal_note,
)
from helpdesk.models import IntakeSource, Message, MessageType, Queue, Ticket
from helpdesk.status import StatusTransitionError, validate_status_transition


@pytest.fixture
def factory(tmp_path: Path):
    engine = create_db_engine(tmp_path / "workspace-services.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        queue = Queue(slug="triage", name="Triage")
        session.add(queue)
        session.flush()
        session.add(
            Ticket(
                ticket_number="HD-NOTE",
                customer_name="Customer",
                customer_email="customer@example.com",
                subject="Subject",
                source=IntakeSource.WEB,
                queue_id=queue.id,
            )
        )
    yield factory
    engine.dispose()


def test_internal_note_is_persisted_as_private_message(factory):
    result = add_internal_note(factory, "HD-NOTE", "  <not customer-facing>  ")

    assert result.ticket_number == "HD-NOTE"
    with session_scope(factory) as session:
        note = session.scalar(select(Message))
        assert note.message_type is MessageType.INTERNAL_NOTE
        assert note.author == DEVELOPMENT_ACTOR
        assert note.body == "<not customer-facing>"
        assert note.created_at.tzinfo is not None


@pytest.mark.parametrize(
    "body, message",
    [
        ("   ", "blank"),
        ("x" * (MAX_INTERNAL_NOTE_LENGTH + 1), "at most"),
    ],
)
def test_internal_note_rejection_does_not_persist(factory, body, message):
    with pytest.raises(InternalNoteError, match=message):
        add_internal_note(factory, "HD-NOTE", body)

    with session_scope(factory) as session:
        assert session.scalar(select(Message)) is None


def test_status_policy_requires_explicit_closed_reopen():
    with pytest.raises(StatusTransitionError, match="explicit"):
        validate_status_transition(
            "closed",
            "open",
            actor=DEVELOPMENT_ACTOR,
            reason="Customer replied",
        )

    event = validate_status_transition(
        "closed",
        "open",
        actor=DEVELOPMENT_ACTOR,
        reason="Customer replied",
        reopen=True,
    )
    assert event.previous.value == "closed"
    assert event.current.value == "open"


def test_status_policy_accepts_only_the_approved_forward_path():
    for current, requested in (
        ("open", "pending"),
        ("pending", "resolved"),
        ("resolved", "closed"),
    ):
        event = validate_status_transition(
            current,
            requested,
            actor=DEVELOPMENT_ACTOR,
            reason="Agent update",
        )
        assert event.previous.value == current
        assert event.current.value == requested
        assert event.actor == DEVELOPMENT_ACTOR
        assert event.reason == "Agent update"


def test_status_policy_rejects_arbitrary_and_unapproved_statuses():
    with pytest.raises(StatusTransitionError, match="invalid"):
        validate_status_transition(
            "open",
            "anything",
            actor=DEVELOPMENT_ACTOR,
            reason="No",
        )
    with pytest.raises(StatusTransitionError, match="not approved"):
        validate_status_transition(
            "resolved",
            "pending",
            actor=DEVELOPMENT_ACTOR,
            reason="No",
        )
