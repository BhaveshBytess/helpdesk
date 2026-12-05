"""Transactional human correction service."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import db
from .audit import record_audit
from .classification.language import classify_language_form
from .models import (
    Category,
    Correction,
    Language,
    LanguageForm,
    Queue,
    Ticket,
    Urgency,
)
from .routing_review import ROUTING_REVIEW_EVENT, routing_review_confirmed
from .sla_persistence import initialize_ticket_sla

DEVELOPMENT_ACTOR = "development-actor"
CLASSIFICATION_EVENT = "classification"
REROUTE_EVENT = "reroute"
SEVERITY_REVIEW_EVENT = "severity_review"
_PRIORITY_RANK = {"low": 1, "normal": 2, "high": 3, "urgent": 4}
_SECURITY_ACTIVE = "active"
_SECURITY_REVIEW_REQUIRED = "review_required"
_SECURITY_REVIEWED = "reviewed_security"
_SECURITY_FALSE_ALARM = "resolved_false_alarm"
_SECURITY_NONE = "none"


class CorrectionError(ValueError):
    """Raised when a requested correction is not valid."""


class TicketNotFoundError(CorrectionError):
    """Raised when the target ticket does not exist."""


class QueueNotFoundError(CorrectionError):
    """Raised when a requested destination queue is missing or inactive."""


@dataclass(frozen=True)
class CorrectionResult:
    """The persisted correction, or a no-op result."""

    changed: bool
    correction_id: int | None = None
    event_type: str | None = None


@dataclass(frozen=True)
class CorrectionReport:
    """Event-observed review populations with explicit denominators.

    A ticket is considered reviewed only when a persisted correction or
    reroute event exists. A no-op request intentionally creates no event and
    therefore cannot falsely increase the reviewed denominator.
    """

    auto_routed_tickets: int
    reviewed_tickets: int
    reviewed_auto_routed_tickets: int
    initially_rerouted_tickets: int
    reroute_events: int
    classification_correction_events: int
    corrected_tickets: int
    unreviewed_auto_routed_tickets: int
    classification_correction_rate_among_reviewed: float
    confirmed_correct_tickets: int = 0


def _value(value: Any) -> str | None:
    return None if value is None else str(getattr(value, "value", value))


def _language_form(language: Language, script: Any) -> LanguageForm:
    return LanguageForm(classify_language_form(_value(language), _value(script)))


def _enum(enum_type: type[Any], value: Any) -> Any:
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        raise CorrectionError(f"invalid {enum_type.__name__}: {value}") from exc


def _validate_actor(actor: str) -> None:
    """Accept historical development records or a server-issued user identity."""

    if actor == DEVELOPMENT_ACTOR:
        return
    if not isinstance(actor, str) or not actor.startswith("user:") or len(actor) <= 5:
        raise CorrectionError("actor identity is not trusted")


def _priority_rank(priority: str | None) -> int:
    return _PRIORITY_RANK.get(str(priority).lower(), 0)


def _has_consequential_downgrade_reason(reason: str) -> bool:
    normalized = " ".join(reason.lower().replace("-", " ").split())
    return "consequential downgrade" in normalized


def _current_security_state(session: Session, ticket: Ticket) -> str:
    """Return reviewed security state without mutating initial evidence fields."""

    latest = session.scalar(
        select(Correction)
        .where(
            Correction.ticket_id == ticket.id,
            Correction.event_type == SEVERITY_REVIEW_EVENT,
        )
        .order_by(Correction.id.desc())
        .limit(1)
    )
    if latest is not None:
        state = latest.corrected_values.get("current_security_state")
        if isinstance(state, str):
            return state
    if ticket.security_escalation:
        return _SECURITY_ACTIVE
    if ticket.security_review_required:
        return _SECURITY_REVIEW_REQUIRED
    return _SECURITY_NONE


def _security_protection_floor(state: str) -> str | None:
    if state == _SECURITY_ACTIVE:
        return "urgent"
    if state in {_SECURITY_REVIEW_REQUIRED, _SECURITY_REVIEWED}:
        return "high"
    return None


def severity_review_available(session: Session, ticket: Ticket) -> bool:
    """Return whether a ticket has an authorized severity-review path."""

    return ticket.severity_review_status == "pending" or _current_security_state(
        session, ticket
    ) in {_SECURITY_ACTIVE, _SECURITY_REVIEW_REQUIRED, _SECURITY_REVIEWED}


class CorrectionService:
    """Apply a human correction and its append-only event atomically."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory

    def correct(
        self,
        ticket_number: str,
        *,
        reason: str,
        language: Language | str | None = None,
        language_form: LanguageForm | str | None = None,
        category: Category | str | None = None,
        urgency: Urgency | str | None = None,
        destination_queue: str | None = None,
        actor: str = DEVELOPMENT_ACTOR,
    ) -> CorrectionResult:
        """Apply a classification correction or a manual reroute.

        ``actor`` is deliberately checked against the sole pre-authentication
        actor. The HTTP boundary never accepts it from the client.
        """

        _validate_actor(actor)
        reason = reason.strip()
        if not reason:
            raise CorrectionError("reason must not be blank")
        if destination_queue is not None and any(
            value is not None for value in (language, language_form, category, urgency)
        ):
            raise CorrectionError(
                "classification correction and reroute are separate events"
            )

        with db.session_scope(self.session_factory) as session:
            ticket = session.scalar(
                select(Ticket).where(Ticket.ticket_number == ticket_number)
            )
            if ticket is None:
                raise TicketNotFoundError(f"ticket not found: {ticket_number}")

            if destination_queue is not None:
                return self._reroute(session, ticket, destination_queue, reason, actor)
            return self._classify(
                session,
                ticket,
                language=language,
                language_form=language_form,
                category=category,
                urgency=urgency,
                reason=reason,
                actor=actor,
            )

    def _classify(
        self,
        session: Session,
        ticket: Ticket,
        *,
        language: Language | str | None,
        language_form: LanguageForm | str | None,
        category: Category | str | None,
        urgency: Urgency | str | None,
        reason: str,
        actor: str,
    ) -> CorrectionResult:
        new_language = (
            _enum(Language, language) if language is not None else ticket.language
        )
        new_category = (
            _enum(Category, category) if category is not None else ticket.category
        )
        new_urgency = _enum(Urgency, urgency) if urgency is not None else ticket.urgency
        if new_language is None and language_form is not None:
            raise CorrectionError("language_form requires a language")
        new_form = (
            _language_form(new_language, ticket.script)
            if language is not None
            else ticket.language_form
        )
        if language_form is not None:
            requested_form = _enum(LanguageForm, language_form)
            if requested_form != _language_form(new_language, ticket.script):
                raise CorrectionError(
                    "language and language_form are inconsistent with script"
                )
            new_form = requested_form

        changes = {
            field: (getattr(ticket, field), value)
            for field, value in (
                ("language", new_language),
                ("language_form", new_form),
                ("category", new_category),
                ("urgency", new_urgency),
            )
            if getattr(ticket, field) != value
        }
        if not changes:
            return CorrectionResult(changed=False)

        security_state = _current_security_state(session, ticket)
        if "urgency" in changes:
            requested_priority = _value(new_urgency) or "normal"
            protection_floor = _security_protection_floor(security_state)
            if protection_floor is not None and _priority_rank(
                requested_priority
            ) < _priority_rank(protection_floor):
                raise CorrectionError(
                    "ordinary correction cannot downgrade security protection; "
                    "use an explicit severity adjudication with a consequential "
                    "downgrade reason"
                )

        previous = {field: _value(old) for field, (old, _) in changes.items()}
        corrected = {field: _value(new) for field, (_, new) in changes.items()}
        if "urgency" in changes:
            previous.update(
                {
                    "operational_priority": ticket.operational_priority,
                    "operational_priority_provisional": (
                        ticket.operational_priority_provisional
                    ),
                    "severity_review_status": ticket.severity_review_status,
                }
            )
            corrected.update(
                {
                    "operational_priority": _value(new_urgency) or "normal",
                    "operational_priority_provisional": False,
                    "severity_review_status": (
                        (
                            "pending"
                            if security_state == _SECURITY_REVIEW_REQUIRED
                            else "corrected"
                        )
                        if ticket.severity_review_status == "pending"
                        else ticket.severity_review_status
                    ),
                }
            )
        for field, (_, value) in changes.items():
            setattr(ticket, field, value)
        if "urgency" in changes:
            ticket.operational_priority = _value(new_urgency) or "normal"
            ticket.operational_priority_provisional = False
            if ticket.severity_review_status == "pending":
                ticket.severity_review_status = corrected["severity_review_status"]
            initialize_ticket_sla(ticket)
        session.flush()
        event = Correction(
            ticket_id=ticket.id,
            actor=actor,
            previous_values=previous,
            corrected_values=corrected,
            event_type=CLASSIFICATION_EVENT,
            reason=reason,
        )
        session.add(event)
        session.flush()
        return CorrectionResult(True, event.id, CLASSIFICATION_EVENT)

    def review_severity(
        self,
        ticket_number: str,
        *,
        reason: str,
        urgency: Urgency | str | None = None,
        actor: str = DEVELOPMENT_ACTOR,
    ) -> CorrectionResult:
        """Record an explicit severity adjudication.

        Initial security evidence is immutable.  A review records the current
        security state on its append-only event instead of overwriting the
        historical escalation flag.
        """

        _validate_actor(actor)
        reason = reason.strip()
        if not reason:
            raise CorrectionError("reason must not be blank")

        with db.session_scope(self.session_factory) as session:
            ticket = session.scalar(
                select(Ticket).where(Ticket.ticket_number == ticket_number)
            )
            if ticket is None:
                raise TicketNotFoundError(f"ticket not found: {ticket_number}")
            security_state = _current_security_state(session, ticket)
            if ticket.severity_review_status != "pending" and security_state not in {
                _SECURITY_ACTIVE,
                _SECURITY_REVIEW_REQUIRED,
                _SECURITY_REVIEWED,
            }:
                raise CorrectionError("severity review is not pending")
            if ticket.urgency is None and urgency is None:
                raise CorrectionError("severity review requires an urgency")

            new_urgency = (
                _enum(Urgency, urgency) if urgency is not None else ticket.urgency
            )
            if new_urgency is None:
                raise CorrectionError("severity review requires an urgency")
            new_priority = _value(new_urgency) or "normal"
            protection_floor = _security_protection_floor(security_state)
            is_downgrade = _priority_rank(new_priority) < _priority_rank(
                protection_floor or ticket.operational_priority
            )
            if (
                security_state
                in {_SECURITY_ACTIVE, _SECURITY_REVIEW_REQUIRED, _SECURITY_REVIEWED}
                and is_downgrade
                and not _has_consequential_downgrade_reason(reason)
            ):
                raise CorrectionError(
                    "security severity downgrade requires a consequential "
                    "downgrade reason"
                )

            if security_state in {
                _SECURITY_ACTIVE,
                _SECURITY_REVIEW_REQUIRED,
                _SECURITY_REVIEWED,
            }:
                current_security_state = (
                    _SECURITY_FALSE_ALARM
                    if is_downgrade
                    else (
                        _SECURITY_ACTIVE
                        if new_priority == "urgent"
                        else _SECURITY_REVIEWED
                    )
                )
            else:
                current_security_state = _SECURITY_NONE
            corrected_status = (
                "confirmed" if new_urgency == ticket.urgency else "corrected"
            )
            previous = {
                "urgency": _value(ticket.urgency),
                "operational_priority": ticket.operational_priority,
                "operational_priority_provisional": (
                    ticket.operational_priority_provisional
                ),
                "severity_review_status": ticket.severity_review_status,
                "historical_security_escalation": ticket.security_escalation,
                "current_security_state": security_state,
            }
            corrected = {
                "urgency": _value(new_urgency),
                "operational_priority": new_priority,
                "operational_priority_provisional": False,
                "severity_review_status": corrected_status,
                "historical_security_escalation": ticket.security_escalation,
                "current_security_state": current_security_state,
            }
            ticket.urgency = new_urgency
            ticket.operational_priority = new_priority
            ticket.operational_priority_provisional = False
            ticket.severity_review_status = corrected_status
            initialize_ticket_sla(ticket)
            session.flush()
            event = Correction(
                ticket_id=ticket.id,
                actor=actor,
                previous_values=previous,
                corrected_values=corrected,
                event_type=SEVERITY_REVIEW_EVENT,
                reason=reason,
            )
            session.add(event)
            session.flush()
            record_audit(
                session,
                actor=actor,
                action="severity_review_adjudicated",
                entity_type="ticket",
                entity_id=ticket.ticket_number,
                details={
                    "current_security_state": current_security_state,
                    "operational_priority": new_priority,
                    "historical_security_escalation": ticket.security_escalation,
                },
            )
            return CorrectionResult(True, event.id, SEVERITY_REVIEW_EVENT)

    def confirm_routing(
        self,
        ticket_number: str,
        *,
        reason: str,
        actor: str = DEVELOPMENT_ACTOR,
    ) -> CorrectionResult:
        """Persist an explicit human confirmation of the current destination."""

        _validate_actor(actor)
        reason = reason.strip()
        if not reason:
            raise CorrectionError("reason must not be blank")

        with db.session_scope(self.session_factory) as session:
            ticket = session.scalar(
                select(Ticket).where(Ticket.ticket_number == ticket_number)
            )
            if ticket is None:
                raise TicketNotFoundError(f"ticket not found: {ticket_number}")
            if routing_review_confirmed(ticket):
                return CorrectionResult(changed=False)

            destination = ticket.queue.slug
            previous = {
                "destination_queue": destination,
                "routing_review_status": "pending",
            }
            corrected = {
                "destination_queue": destination,
                "routing_review_status": "confirmed",
            }
            event = Correction(
                ticket_id=ticket.id,
                actor=actor,
                previous_values=previous,
                corrected_values=corrected,
                event_type=ROUTING_REVIEW_EVENT,
                reason=reason,
            )
            session.add(event)
            session.flush()
            record_audit(
                session,
                actor=actor,
                action="routing_review_confirmed",
                entity_type="ticket",
                entity_id=ticket.ticket_number,
                details={"destination_queue": destination},
            )
            return CorrectionResult(True, event.id, ROUTING_REVIEW_EVENT)

    def _reroute(
        self,
        session: Session,
        ticket: Ticket,
        destination_slug: str,
        reason: str,
        actor: str,
    ) -> CorrectionResult:
        queue = session.scalar(select(Queue).where(Queue.slug == destination_slug))
        if queue is None or not queue.is_active:
            raise QueueNotFoundError(
                f"active destination queue not found: {destination_slug}"
            )
        if ticket.queue_id == queue.id:
            return CorrectionResult(changed=False)

        previous = {"destination_queue": ticket.queue.slug}
        corrected = {"destination_queue": queue.slug}
        ticket.queue_id = queue.id
        session.flush()
        event = Correction(
            ticket_id=ticket.id,
            actor=actor,
            previous_values=previous,
            corrected_values=corrected,
            event_type=REROUTE_EVENT,
            reason=reason,
        )
        session.add(event)
        session.flush()
        return CorrectionResult(True, event.id, REROUTE_EVENT)


def correction_report(factory: sessionmaker[Session]) -> CorrectionReport:
    """Return event populations without treating unreviewed rows as correct."""

    with factory() as session:
        auto_routed_ids = {
            ticket_id
            for (ticket_id,) in session.execute(
                select(Ticket.id).where(
                    Ticket.automatic_classification_succeeded.is_(True),
                    Ticket.initial_route_queue_id.is_not(None),
                )
            )
        }
        events = list(session.scalars(select(Correction).order_by(Correction.id)).all())

    events_by_ticket: dict[int, list[Correction]] = {}
    for event in events:
        events_by_ticket.setdefault(event.ticket_id, []).append(event)
    reviewed_ids = set(events_by_ticket)
    reviewed_auto = reviewed_ids & auto_routed_ids
    initially_rerouted = {
        ticket_id
        for ticket_id, ticket_events in events_by_ticket.items()
        if ticket_events[0].event_type == REROUTE_EVENT
    }
    reroute_events = sum(event.event_type == REROUTE_EVENT for event in events)
    classification_events = sum(
        event.event_type == CLASSIFICATION_EVENT for event in events
    )
    classification_ticket_ids = {
        event.ticket_id for event in events if event.event_type == CLASSIFICATION_EVENT
    }
    confirmed_correct_ids = {
        event.ticket_id
        for event in events
        if event.event_type == SEVERITY_REVIEW_EVENT
        and event.corrected_values.get("severity_review_status") == "confirmed"
    }
    return CorrectionReport(
        auto_routed_tickets=len(auto_routed_ids),
        reviewed_tickets=len(reviewed_ids),
        reviewed_auto_routed_tickets=len(reviewed_auto),
        initially_rerouted_tickets=len(initially_rerouted),
        reroute_events=reroute_events,
        classification_correction_events=classification_events,
        corrected_tickets=len(classification_ticket_ids),
        unreviewed_auto_routed_tickets=len(auto_routed_ids - reviewed_auto),
        classification_correction_rate_among_reviewed=(
            len(classification_ticket_ids) / len(reviewed_ids) if reviewed_ids else 0.0
        ),
        confirmed_correct_tickets=len(confirmed_correct_ids),
    )


def correct_ticket(
    session_factory: sessionmaker[Session], ticket_number: str, **kwargs: Any
) -> CorrectionResult:
    """Convenience entry point for the trusted application boundary."""

    return CorrectionService(session_factory).correct(ticket_number, **kwargs)
