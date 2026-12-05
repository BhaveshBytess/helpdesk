"""Transactional persistence for private agent notes."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import db
from .models import Message, MessageType, Ticket

DEVELOPMENT_ACTOR = "development-actor"
MAX_INTERNAL_NOTE_LENGTH = 10_000


class InternalNoteError(ValueError):
    """Raised when an internal note cannot be accepted."""


class InternalNoteTicketNotFoundError(InternalNoteError):
    """Raised when an internal note targets an unknown ticket."""


@dataclass(frozen=True)
class InternalNoteResult:
    message_id: int
    ticket_number: str


def add_internal_note(
    factory: sessionmaker[Session],
    ticket_number: str,
    body: str,
    *,
    actor: str = DEVELOPMENT_ACTOR,
) -> InternalNoteResult:
    """Persist one private note and its trusted development actor atomically."""

    if not (
        actor == DEVELOPMENT_ACTOR
        or isinstance(actor, str)
        and actor.startswith("user:")
        and len(actor) > 5
    ):
        raise InternalNoteError("actor identity is not trusted")
    if not isinstance(body, str):
        raise InternalNoteError("note must be text")
    body = body.strip()
    if not body:
        raise InternalNoteError("note must not be blank")
    if len(body) > MAX_INTERNAL_NOTE_LENGTH:
        raise InternalNoteError(
            f"note must be at most {MAX_INTERNAL_NOTE_LENGTH} characters"
        )

    with db.session_scope(factory) as session:
        ticket = session.scalar(
            select(Ticket).where(Ticket.ticket_number == ticket_number)
        )
        if ticket is None:
            raise InternalNoteTicketNotFoundError(f"ticket not found: {ticket_number}")
        message = Message(
            ticket_id=ticket.id,
            message_type=MessageType.INTERNAL_NOTE,
            author=actor,
            body=body,
        )
        session.add(message)
        session.flush()
        return InternalNoteResult(message.id, ticket.ticket_number)
