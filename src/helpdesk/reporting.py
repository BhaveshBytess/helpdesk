"""Bounded, read-only operational reporting over persisted helpdesk state.

Reports deliberately use the current ticket as the scope anchor.  Initial
decision fields and append-only events are read as evidence; they are never
reconstructed from current state or from the training corpus.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, sessionmaker

from .models import (
    Category,
    Correction,
    IntakeSource,
    Message,
    MessageType,
    Queue,
    Ticket,
    TicketStatus,
    Urgency,
)
from .models.base import utc_now
from .sla import SLAConfig, SLAInput, SLAMessage, SLAService
from .sla_persistence import sla_status

UTC = timezone.utc
MAX_REPORT_TICKETS = 5_000
REVIEW_EVENT_TYPES = frozenset({"classification", "reroute"})
SEVERITY_REVIEW_EVENT = "severity_review"


class ReportingError(ValueError):
    """Base error for invalid or unbounded report requests."""


class ReportFilterError(ReportingError):
    """Raised when a report filter is invalid."""


class ReportTooLargeError(ReportingError):
    """Raised instead of returning partial denominators."""


@dataclass(frozen=True)
class ReportFilters:
    """One consistent filter set applied to every report metric.

    Dates are inclusive UTC calendar dates based on ``tickets.created_at``.
    Other filters use current persisted ticket state, including the current
    queue.  Event and response metrics are then restricted to those tickets.
    """

    start_date: date | None = None
    end_date: date | None = None
    queue_slug: str | None = None
    status: str | None = None
    urgency: str | None = None
    operational_priority: str | None = None
    category: str | None = None
    source: str | None = None

    def __post_init__(self) -> None:
        if self.start_date and not isinstance(self.start_date, date):
            raise ReportFilterError("start_date must be a date")
        if self.end_date and not isinstance(self.end_date, date):
            raise ReportFilterError("end_date must be a date")
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ReportFilterError("start_date cannot be after end_date")
        for field in (
            "queue_slug",
            "status",
            "urgency",
            "operational_priority",
            "category",
            "source",
        ):
            value = getattr(self, field)
            if value is not None and not value.strip():
                raise ReportFilterError(f"{field} must not be blank")

    @property
    def end_exclusive(self) -> datetime | None:
        if self.end_date is None:
            return None
        return datetime.combine(self.end_date + timedelta(days=1), time.min, tzinfo=UTC)

    @property
    def start_inclusive(self) -> datetime | None:
        if self.start_date is None:
            return None
        return datetime.combine(self.start_date, time.min, tzinfo=UTC)

    def as_query(self) -> dict[str, str]:
        """Return stable query parameter names for the report template."""

        return {
            key: str(value)
            for key, value in (
                ("start_date", self.start_date),
                ("end_date", self.end_date),
                ("queue", self.queue_slug),
                ("status", self.status),
                ("urgency", self.urgency),
                ("operational_priority", self.operational_priority),
                ("category", self.category),
                ("source", self.source),
            )
            if value is not None
        }


@dataclass(frozen=True)
class Rate:
    """A ratio with an explicit denominator and undefined zero case."""

    numerator: int
    denominator: int

    @property
    def value(self) -> float | None:
        if self.denominator == 0:
            return None
        return self.numerator / self.denominator

    @property
    def percent(self) -> str:
        value = self.value
        return "—" if value is None else f"{value * 100:.1f}%"


def rate_value(rate: Rate) -> float | None:
    """Small test/UI helper exposing the ratio without hiding its denominator."""

    return rate.value


@dataclass(frozen=True)
class BreakdownRow:
    label: str
    count: int


@dataclass(frozen=True)
class RoutingMetrics:
    initial_route_recorded: int
    automatic_route_recorded: int
    current_route_comparable: int
    current_route_matches_initial: int
    current_route_changed: int
    initial_current_match_rate: Rate


@dataclass(frozen=True)
class CorrectionMetrics:
    auto_routed_tickets: int
    reviewed_tickets: int
    reviewed_auto_routed_tickets: int
    initially_rerouted_tickets: int
    reroute_events: int
    classification_correction_events: int
    corrected_tickets: int
    unreviewed_auto_routed_tickets: int
    correction_rate_among_reviewed: Rate
    confirmed_correct_tickets: int
    severity_review_events: int


@dataclass(frozen=True)
class SLAMetrics:
    eligible_tickets: int
    answered_tickets: int
    timely_responses: int
    late_responses: int
    awaiting_first_response: int
    unanswered_overdue: int
    pending_severity_reviews: int
    overdue_severity_reviews: int
    response_rate: Rate
    timely_response_rate: Rate


@dataclass(frozen=True)
class EvidenceSemantics:
    """Names what each evidence population means and refuses gold inference."""

    initial: str
    current: str
    gold_available: bool
    gold_metrics: str


@dataclass(frozen=True)
class OperationalReport:
    filters: ReportFilters
    generated_at: datetime
    scope_count: int
    max_scope: int
    breakdowns: Mapping[str, tuple[BreakdownRow, ...]]
    routing: RoutingMetrics
    corrections: CorrectionMetrics
    sla: SLAMetrics
    evidence: EvidenceSemantics

    @property
    def bounded(self) -> bool:
        return self.scope_count <= self.max_scope

    @property
    def scope_label(self) -> str:
        if self.filters.start_date or self.filters.end_date:
            start = self.filters.start_date or "beginning"
            end = self.filters.end_date or "today"
            return f"{start} through {end} UTC"
        return "all persisted ticket creation dates"


class OperationalReportingService:
    """Build an exact report from a bounded set of persisted tickets."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        sla_config: SLAConfig | None = None,
        max_tickets: int = MAX_REPORT_TICKETS,
    ) -> None:
        if max_tickets < 1:
            raise ValueError("max_tickets must be positive")
        self.session_factory = session_factory
        self.sla_config = sla_config or SLAConfig()
        self.max_tickets = max_tickets

    def build(
        self,
        filters: ReportFilters | None = None,
        *,
        now: datetime | None = None,
    ) -> OperationalReport:
        filters = filters or ReportFilters()
        now = _utc(now or utc_now())
        conditions = self._conditions(filters)

        with self.session_factory() as session:
            scope_count = self._scope_count(session, conditions)
            if scope_count > self.max_tickets:
                raise ReportTooLargeError(
                    f"report scope has {scope_count} tickets; bounded reports "
                    f"allow at most {self.max_tickets}"
                )
            ticket_ids = self._ticket_ids(session, conditions)
            tickets = self._tickets(session, ticket_ids)
            replies = self._replies(session, ticket_ids)
            corrections = self._corrections(session, ticket_ids)
            breakdowns = self._breakdowns(session, conditions)

        return OperationalReport(
            filters=filters,
            generated_at=now,
            scope_count=scope_count,
            max_scope=self.max_tickets,
            breakdowns=breakdowns,
            routing=self._routing_metrics(tickets),
            corrections=self._correction_metrics(tickets, corrections),
            sla=self._sla_metrics(tickets, replies, corrections, now),
            evidence=EvidenceSemantics(
                initial=(
                    "Immutable initial route/decision fields persisted at intake "
                    "(`initial_*`, successful automatic decision)."
                ),
                current=(
                    "Mutable current ticket fields and current queue after "
                    "human corrections/reroutes."
                ),
                gold_available=False,
                gold_metrics=(
                    "unavailable: this persistence layer has no gold-label entity; "
                    "current sample labels are not treated as gold evidence"
                ),
            ),
        )

    def _conditions(self, filters: ReportFilters) -> list[Any]:
        allowed = {
            "status": {member.value for member in TicketStatus},
            "urgency": {member.value for member in Urgency},
            "operational_priority": {"low", "normal", "high", "urgent"},
            "category": {member.value for member in Category},
            "source": {member.value for member in IntakeSource},
        }
        conditions: list[Any] = []
        if filters.start_inclusive is not None:
            conditions.append(Ticket.created_at >= filters.start_inclusive)
        if filters.end_exclusive is not None:
            conditions.append(Ticket.created_at < filters.end_exclusive)
        if filters.queue_slug is not None:
            conditions.append(Queue.slug == filters.queue_slug)
        for field, values in allowed.items():
            value = getattr(filters, field)
            if value is not None:
                if value not in values:
                    raise ReportFilterError(f"invalid {field}: {value}")
                conditions.append(getattr(Ticket, field) == value)
        return conditions

    @staticmethod
    def _scope_count(session: Session, conditions: list[Any]) -> int:
        query = (
            select(func.count(Ticket.id))
            .select_from(Ticket)
            .join(Queue, Ticket.queue_id == Queue.id)
        )
        return int(session.scalar(query.where(*conditions)) or 0)

    def _ticket_ids(self, session: Session, conditions: list[Any]) -> list[int]:
        query = (
            select(Ticket.id)
            .select_from(Ticket)
            .join(Queue, Ticket.queue_id == Queue.id)
            .where(*conditions)
            .order_by(Ticket.id.asc())
            .limit(self.max_tickets)
        )
        return list(session.scalars(query).all())

    @staticmethod
    def _tickets(session: Session, ticket_ids: list[int]) -> list[Ticket]:
        if not ticket_ids:
            return []
        rows = session.scalars(
            select(Ticket)
            .options(joinedload(Ticket.queue))
            .where(Ticket.id.in_(ticket_ids))
        ).all()
        by_id = {ticket.id: ticket for ticket in rows}
        return [by_id[ticket_id] for ticket_id in ticket_ids]

    @staticmethod
    def _replies(session: Session, ticket_ids: list[int]) -> dict[int, list[datetime]]:
        if not ticket_ids:
            return {}
        rows = session.execute(
            select(Message.ticket_id, Message.created_at)
            .where(
                Message.ticket_id.in_(ticket_ids),
                Message.message_type == MessageType.REPLY,
            )
            .order_by(
                Message.ticket_id.asc(), Message.created_at.asc(), Message.id.asc()
            )
        ).all()
        replies: dict[int, list[datetime]] = defaultdict(list)
        for ticket_id, created_at in rows:
            replies[ticket_id].append(created_at)
        return replies

    @staticmethod
    def _corrections(session: Session, ticket_ids: list[int]) -> list[Correction]:
        if not ticket_ids:
            return []
        return list(
            session.scalars(
                select(Correction)
                .where(Correction.ticket_id.in_(ticket_ids))
                .order_by(Correction.created_at.asc(), Correction.id.asc())
            ).all()
        )

    @staticmethod
    def _breakdowns(
        session: Session, conditions: list[Any]
    ) -> dict[str, tuple[BreakdownRow, ...]]:
        columns = {
            "queue": Queue.slug,
            "status": Ticket.status,
            "urgency": Ticket.urgency,
            "operational_priority": Ticket.operational_priority,
            "category": Ticket.category,
            "source": Ticket.source,
        }
        result: dict[str, tuple[BreakdownRow, ...]] = {}
        for name, column in columns.items():
            rows = session.execute(
                select(column, func.count(Ticket.id))
                .select_from(Ticket)
                .join(Queue, Ticket.queue_id == Queue.id)
                .where(*conditions)
                .group_by(column)
                .order_by(column.asc())
            ).all()
            result[name] = tuple(
                BreakdownRow(
                    label=_label(value, unknown="unclassified"),
                    count=int(count),
                )
                for value, count in rows
            )
        return result

    @staticmethod
    def _routing_metrics(tickets: list[Ticket]) -> RoutingMetrics:
        initial = [
            ticket for ticket in tickets if ticket.initial_route_queue_id is not None
        ]
        comparable = [
            ticket
            for ticket in initial
            if ticket.queue_id is not None and ticket.initial_route_queue_id is not None
        ]
        matches = [
            ticket
            for ticket in comparable
            if ticket.queue_id == ticket.initial_route_queue_id
        ]
        automatic = [
            ticket
            for ticket in initial
            if ticket.automatic_classification_succeeded is True
        ]
        return RoutingMetrics(
            initial_route_recorded=len(initial),
            automatic_route_recorded=len(automatic),
            current_route_comparable=len(comparable),
            current_route_matches_initial=len(matches),
            current_route_changed=len(comparable) - len(matches),
            initial_current_match_rate=Rate(len(matches), len(comparable)),
        )

    @staticmethod
    def _correction_metrics(
        tickets: list[Ticket], events: list[Correction]
    ) -> CorrectionMetrics:
        ticket_ids = {ticket.id for ticket in tickets}
        auto_ids = {
            ticket.id
            for ticket in tickets
            if ticket.automatic_classification_succeeded is True
            and ticket.initial_route_queue_id is not None
        }
        review_events = [
            event for event in events if event.event_type in REVIEW_EVENT_TYPES
        ]
        events_by_ticket: dict[int, list[Correction]] = defaultdict(list)
        for event in review_events:
            events_by_ticket[event.ticket_id].append(event)
        reviewed_ids = set(events_by_ticket)
        classification_events = [
            event for event in review_events if event.event_type == "classification"
        ]
        reroutes = [event for event in review_events if event.event_type == "reroute"]
        corrected_ids = {event.ticket_id for event in classification_events}
        initially_rerouted = {
            ticket_id
            for ticket_id, ticket_events in events_by_ticket.items()
            if ticket_events[0].event_type == "reroute"
        }
        confirmed_ids = {
            event.ticket_id
            for event in events
            if event.event_type == SEVERITY_REVIEW_EVENT
            and event.corrected_values.get("severity_review_status") == "confirmed"
        }
        severity_reviewed = {
            event.ticket_id
            for event in events
            if event.event_type == SEVERITY_REVIEW_EVENT
        }
        # Keep this guard explicit: event rows should already be scoped by the
        # ticket-id query, but never let a malformed row widen a denominator.
        reviewed_ids &= ticket_ids
        return CorrectionMetrics(
            auto_routed_tickets=len(auto_ids),
            reviewed_tickets=len(reviewed_ids),
            reviewed_auto_routed_tickets=len(reviewed_ids & auto_ids),
            initially_rerouted_tickets=len(initially_rerouted),
            reroute_events=len(reroutes),
            classification_correction_events=len(classification_events),
            corrected_tickets=len(corrected_ids),
            unreviewed_auto_routed_tickets=len(auto_ids - reviewed_ids),
            correction_rate_among_reviewed=Rate(len(corrected_ids), len(reviewed_ids)),
            confirmed_correct_tickets=len(confirmed_ids),
            severity_review_events=len(severity_reviewed),
        )

    def _sla_metrics(
        self,
        tickets: list[Ticket],
        replies: Mapping[int, list[datetime]],
        events: list[Correction],
        now: datetime,
    ) -> SLAMetrics:
        service = SLAService(self.sla_config, now=lambda: now)
        answered = timely = late = awaiting = unanswered_overdue = 0
        pending = overdue_reviews = 0
        for ticket in tickets:
            result = service.calculate(
                SLAInput(
                    created_at=ticket.created_at,
                    operational_priority=ticket.operational_priority,
                    messages=(
                        SLAMessage(MessageType.REPLY.value, created_at)
                        for created_at in replies.get(ticket.id, [])
                    ),
                    severity_review_status=ticket.severity_review_status,
                    response_deadline=ticket.first_response_deadline,
                    review_deadline=ticket.severity_review_deadline,
                )
            )
            status = sla_status(result)
            if result.first_reply_at is not None:
                answered += 1
                if result.response_met:
                    timely += 1
                else:
                    late += 1
            elif status == "unanswered_overdue":
                unanswered_overdue += 1
            else:
                awaiting += 1
            if result.pending_severity_review:
                pending += 1
                if result.review_overdue:
                    overdue_reviews += 1
        del events  # severity completion timing is not an SLAService output.
        return SLAMetrics(
            eligible_tickets=len(tickets),
            answered_tickets=answered,
            timely_responses=timely,
            late_responses=late,
            awaiting_first_response=awaiting,
            unanswered_overdue=unanswered_overdue,
            pending_severity_reviews=pending,
            overdue_severity_reviews=overdue_reviews,
            response_rate=Rate(answered, len(tickets)),
            timely_response_rate=Rate(timely, answered),
        )


def _label(value: object, *, unknown: str) -> str:
    if value is None:
        return unknown
    return str(getattr(value, "value", value))


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ReportFilterError("report timestamps must be timezone-aware")
    return value.astimezone(UTC)
