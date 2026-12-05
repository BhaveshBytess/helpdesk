"""Conservative release-mode routing review state.

Initial statistical routing remains useful as a queue placement proposal, but
it is not treated as a confirmed human decision.  The existing append-only
``Correction`` table is the review ledger, so this module adds no persistence
surface or alternate routing path.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from .models import Correction, Ticket
from .models.base import utc_now
from .sla import SLAConfig

ROUTING_REVIEW_EVENT = "routing_review"
ROUTING_REVIEW_TARGET = SLAConfig().severe_review_target
_CONFIRMING_EVENTS = frozenset({ROUTING_REVIEW_EVENT, "reroute"})


@dataclass(frozen=True)
class RoutingReviewState:
    """Server-derived release-mode state for one ticket."""

    status: str
    confirmed: bool
    provisional: bool
    deadline: datetime
    overdue: bool
    deadline_seconds: int


def routing_review_confirmed(
    ticket: Ticket, corrections: Iterable[Correction] | None = None
) -> bool:
    """Return whether a trusted human has explicitly decided the route.

    A reroute is itself an explicit human destination decision.  A plain
    classification correction is deliberately not enough: it may leave the
    existing queue untouched and therefore cannot silently confirm routing.
    """

    events = ticket.corrections if corrections is None else corrections
    return any(event.event_type in _CONFIRMING_EVENTS for event in events)


def routing_review_state(
    ticket: Ticket,
    *,
    corrections: Iterable[Correction] | None = None,
    now: datetime | None = None,
) -> RoutingReviewState:
    """Calculate bounded review state without mutating the ticket."""

    if ticket.created_at is None:
        raise ValueError("ticket creation time is required for routing review")
    server_now = now or utc_now()
    deadline = ticket.created_at + ROUTING_REVIEW_TARGET
    confirmed = routing_review_confirmed(ticket, corrections)
    overdue = not confirmed and server_now > deadline
    remaining = int(abs((deadline - server_now).total_seconds()))
    return RoutingReviewState(
        status="confirmed" if confirmed else "pending",
        confirmed=confirmed,
        provisional=not confirmed,
        deadline=deadline,
        overdue=overdue,
        deadline_seconds=remaining,
    )


def routing_review_context(
    ticket: Ticket,
    *,
    corrections: Iterable[Correction] | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    """Return template-safe values for inbox and detail views."""

    state = routing_review_state(ticket, corrections=corrections, now=now)
    return {
        "status": state.status,
        "status_label": (
            "Confirmed by human" if state.confirmed else "Pending human confirmation"
        ),
        "confirmed": state.confirmed,
        "provisional": state.provisional,
        "deadline": state.deadline,
        "deadline_iso": state.deadline.isoformat(),
        "review_deadline": state.deadline,
        "review_deadline_iso": state.deadline.isoformat(),
        "overdue": state.overdue,
        "review_overdue": state.overdue,
        "deadline_seconds": state.deadline_seconds,
    }
