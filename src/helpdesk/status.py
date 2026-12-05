"""Atomic status transition policy and persistence for the agent workspace."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import db
from .models import Ticket, TicketStatus, TicketStatusEvent

DEVELOPMENT_ACTOR = "development-actor"


class StatusTransitionError(ValueError):
    """Raised when a requested status transition is not approved."""


class StatusTicketNotFoundError(StatusTransitionError):
    """Raised when a status change targets an unknown ticket."""


@dataclass(frozen=True)
class StatusTransition:
    previous: TicketStatus
    current: TicketStatus
    actor: str
    reason: str


_ALLOWED_TRANSITIONS: dict[TicketStatus, frozenset[TicketStatus]] = {
    TicketStatus.OPEN: frozenset({TicketStatus.PENDING, TicketStatus.RESOLVED}),
    TicketStatus.PENDING: frozenset({TicketStatus.OPEN, TicketStatus.RESOLVED}),
    TicketStatus.RESOLVED: frozenset({TicketStatus.OPEN, TicketStatus.CLOSED}),
    TicketStatus.CLOSED: frozenset({TicketStatus.OPEN}),
}


def validate_status_transition(
    current: TicketStatus | str,
    requested: TicketStatus | str,
    *,
    actor: str,
    reason: str,
    reopen: bool = False,
) -> StatusTransition:
    """Validate an approved transition without mutating ticket state.

    Reopening is explicit: a ``closed`` ticket may only move to ``open`` when
    ``reopen=True``.  The returned value is the event payload the parent
    persistence integration should write atomically with the ticket update.
    """

    if not (
        actor == DEVELOPMENT_ACTOR
        or isinstance(actor, str)
        and actor.startswith("user:")
        and len(actor) > 5
    ):
        raise StatusTransitionError("actor identity is not trusted")
    if not isinstance(reason, str):
        raise StatusTransitionError("reason must be text")
    reason = reason.strip()
    if not reason:
        raise StatusTransitionError("reason must not be blank")
    try:
        previous_status = TicketStatus(current)
        next_status = TicketStatus(requested)
    except (TypeError, ValueError) as exc:
        raise StatusTransitionError("invalid ticket status") from exc

    if previous_status == next_status:
        raise StatusTransitionError("ticket is already in that status")
    if previous_status == TicketStatus.CLOSED and not reopen:
        raise StatusTransitionError("reopening a closed ticket must be explicit")
    if next_status not in _ALLOWED_TRANSITIONS[previous_status]:
        raise StatusTransitionError(
            f"status transition {previous_status.value} -> {next_status.value} "
            "is not approved"
        )
    if previous_status == TicketStatus.CLOSED and next_status != TicketStatus.OPEN:
        raise StatusTransitionError("closed tickets may only be reopened as open")
    return StatusTransition(previous_status, next_status, actor, reason)


@dataclass(frozen=True)
class StatusChangeResult:
    ticket_number: str
    event_id: int
    transition: StatusTransition


def change_ticket_status(
    factory: sessionmaker[Session],
    ticket_number: str,
    requested: TicketStatus | str,
    *,
    reason: str,
    actor: str = DEVELOPMENT_ACTOR,
    reopen: bool = False,
) -> StatusChangeResult:
    """Update a ticket and append its status event in one transaction."""

    with db.session_scope(factory) as session:
        ticket = session.scalar(
            select(Ticket).where(Ticket.ticket_number == ticket_number)
        )
        if ticket is None:
            raise StatusTicketNotFoundError(f"ticket not found: {ticket_number}")
        transition = validate_status_transition(
            ticket.status,
            requested,
            actor=actor,
            reason=reason,
            reopen=reopen,
        )
        ticket.status = transition.current
        event = TicketStatusEvent(
            ticket_id=ticket.id,
            previous_status=transition.previous,
            new_status=transition.current,
            actor=transition.actor,
            reason=transition.reason,
        )
        session.add(event)
        session.flush()
        return StatusChangeResult(ticket.ticket_number, event.id, transition)
