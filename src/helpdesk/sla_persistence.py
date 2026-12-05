"""Database adapters for the centralized first-response SLA policy."""

from __future__ import annotations

from datetime import datetime

from .models import Ticket
from .models.base import utc_now
from .sla import SLAConfig, SLAInput, SLAMessage, SLAResult, SLAService


def initialize_ticket_sla(ticket: Ticket, *, config: SLAConfig | None = None) -> None:
    """Persist the strictest response deadline without inventing response times."""

    config = config or SLAConfig()
    created = ticket.created_at
    if created is None:
        raise ValueError("ticket creation time is required before SLA initialization")
    service = SLAService(config, now=lambda: created)
    result = service.calculate(
        SLAInput(
            created_at=created,
            operational_priority=ticket.operational_priority,
            severity_review_status=ticket.severity_review_status,
            response_deadline=ticket.first_response_deadline,
            review_deadline=ticket.severity_review_deadline,
        )
    )
    ticket.first_response_deadline = result.response_deadline
    if (
        ticket.severity_review_status == "pending"
        and ticket.severity_review_deadline is None
    ):
        ticket.severity_review_deadline = result.review_deadline


def calculate_ticket_sla(
    ticket: Ticket,
    *,
    now: datetime | None = None,
    config: SLAConfig | None = None,
) -> SLAResult:
    """Adapt persisted ticket/message rows to the pure SLA service."""

    config = config or SLAConfig()
    service = SLAService(config, now=(lambda: now) if now is not None else None)
    return service.calculate(
        SLAInput(
            created_at=ticket.created_at,
            operational_priority=ticket.operational_priority,
            messages=(
                SLAMessage(str(message.message_type), message.created_at)
                for message in ticket.messages
            ),
            severity_review_status=ticket.severity_review_status,
            response_deadline=ticket.first_response_deadline,
            review_deadline=ticket.severity_review_deadline,
            first_response_at=ticket.first_response_at,
        )
    )


def sla_status(result: SLAResult) -> str:
    """Return the stable UI/reporting state for a first-response result."""

    if result.first_reply_at is None:
        return (
            "unanswered_overdue"
            if result.response_overdue
            else "awaiting_first_response"
        )
    return (
        "responded_within_target" if result.response_met else "responded_after_target"
    )


def deadline_delta_seconds(result: SLAResult, *, now: datetime) -> int:
    """Return server-calculated seconds remaining, or seconds past breach."""

    deadline = result.response_deadline
    delta = deadline - now
    return int(abs(delta.total_seconds()))


def sla_context(
    ticket: Ticket, *, now: datetime | None = None, config: SLAConfig | None = None
) -> dict[str, object]:
    """Build server-authoritative values for inbox/detail templates."""

    server_now = now or utc_now()
    result = calculate_ticket_sla(ticket, now=server_now, config=config)
    status = sla_status(result)
    overdue = result.response_overdue or status == "responded_after_target"
    return {
        "status": status,
        "status_label": {
            "awaiting_first_response": "Awaiting first response",
            "responded_within_target": "Response provided within target",
            "responded_after_target": "Response provided after target",
            "unanswered_overdue": "Unanswered and overdue",
        }[status],
        "response_deadline": result.response_deadline,
        "response_deadline_iso": result.response_deadline.isoformat(),
        "first_reply_at": result.first_reply_at,
        "response_met": result.response_met,
        "response_overdue": overdue,
        "response_delta_seconds": deadline_delta_seconds(result, now=server_now),
        "pending_severity_review": result.pending_severity_review,
        "review_deadline": result.review_deadline,
        "review_deadline_iso": (
            result.review_deadline.isoformat() if result.review_deadline else None
        ),
        "review_overdue": result.review_overdue,
        "server_now": server_now,
    }
