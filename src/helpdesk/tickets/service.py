"""Validated, atomic ticket intake."""

import secrets
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, EmailStr, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from ..classification.service import (
    ClassificationDecision,
    ClassificationFailure,
    UnifiedClassifier,
    decide,
)
from ..db import session_scope
from ..models import (
    IntakeSource,
    Message,
    MessageType,
    Prediction,
    Queue,
    RoutingRule,
    Ticket,
    TicketStatus,
)
from ..sla_persistence import initialize_ticket_sla

MAX_TICKET_NUMBER_ATTEMPTS = 5


class TicketCreateInput(BaseModel):
    """The client-controlled fields accepted by ticket creation."""

    model_config = ConfigDict(extra="forbid")

    customer_name: str
    customer_email: EmailStr
    subject: str
    body: str
    source: IntakeSource

    @field_validator("customer_name", "subject")
    @classmethod
    def trim_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("customer_name")
    @classmethod
    def name_length(cls, value: str) -> str:
        if len(value) > 120:
            raise ValueError("must be at most 120 characters")
        return value

    @field_validator("subject")
    @classmethod
    def subject_length(cls, value: str) -> str:
        if len(value) > 200:
            raise ValueError("must be at most 200 characters")
        return value

    @field_validator("body")
    @classmethod
    def body_content(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        if len(value) > 10000:
            raise ValueError("must be at most 10000 characters")
        return value

    @field_validator("customer_email", mode="before")
    @classmethod
    def email_length(cls, value: object) -> object:
        if isinstance(value, str) and len(value.strip()) > 254:
            raise ValueError("must be at most 254 characters")
        return value


@dataclass(frozen=True)
class TicketCreationResult:
    """Identifiers safe for returning from the intake boundary."""

    ticket_id: int
    ticket_number: str


class TriageQueueUnavailableError(RuntimeError):
    """Raised when the required active triage queue is unavailable."""


class _TicketNumberCollision(Exception):
    """Internal signal used to retry a failed unique ticket-number insert."""


class _IdempotencyCollision(Exception):
    """Internal signal used to resolve a concurrent public submission retry."""


def _new_ticket_number() -> str:
    return f"HD-{secrets.token_hex(8).upper()}"


class TicketCreationService:
    """Create a ticket and its initial customer message in one transaction."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        max_number_attempts: int = MAX_TICKET_NUMBER_ATTEMPTS,
        classifier: UnifiedClassifier | None = None,
    ) -> None:
        if max_number_attempts < 1:
            raise ValueError("max_number_attempts must be positive")
        self.session_factory = session_factory
        self.max_number_attempts = max_number_attempts
        self.classifier = classifier

    def create(
        self,
        intake: TicketCreateInput,
        *,
        idempotency_key: str | None = None,
    ) -> TicketCreationResult:
        """Validate and persist one unclassified ticket."""

        intake = (
            intake
            if isinstance(intake, TicketCreateInput)
            else TicketCreateInput.model_validate(intake)
        )
        if idempotency_key is not None:
            existing = self._find_idempotent_result(idempotency_key)
            if existing is not None:
                return existing
        for attempt in range(self.max_number_attempts):
            try:
                return self._create_once(intake, idempotency_key=idempotency_key)
            except _TicketNumberCollision:
                if attempt + 1 == self.max_number_attempts:
                    raise RuntimeError(
                        "could not allocate a unique ticket number after "
                        f"{self.max_number_attempts} attempts"
                    ) from None
            except _IdempotencyCollision as exc:
                if idempotency_key is None:
                    raise
                existing = self._find_idempotent_result(idempotency_key)
                if existing is not None:
                    return existing
                if attempt + 1 == self.max_number_attempts:
                    cause = exc.__cause__
                    if cause is not None:
                        raise cause from exc
                    raise
        raise AssertionError("unreachable")

    def _create_once(
        self,
        intake: TicketCreateInput,
        *,
        idempotency_key: str | None = None,
    ) -> TicketCreationResult:
        ticket_number = _new_ticket_number()
        decision = self._classify_before_write(intake) if self.classifier else None
        with session_scope(self.session_factory) as session:
            if idempotency_key is not None:
                existing = self._find_idempotent_result_in_session(
                    session, idempotency_key
                )
                if existing is not None:
                    return existing
            triage = session.scalar(select(Queue).where(Queue.slug == "triage"))
            if decision is None and triage is None:
                raise TriageQueueUnavailableError(
                    "active triage queue is required for ticket creation"
                )
            if decision is None and not triage.is_active:
                raise TriageQueueUnavailableError(
                    "active triage queue is required; triage is inactive"
                )

            destination = (
                session.get(Queue, decision.destination_queue_id)
                if decision is not None
                else triage
            )
            if destination is None or not destination.is_active:
                raise ClassificationFailure("destination_queue_unavailable")

            effective = decision.effective if decision is not None else None
            ticket = Ticket(
                ticket_number=ticket_number,
                customer_name=intake.customer_name,
                customer_email=str(intake.customer_email),
                subject=intake.subject,
                source=intake.source,
                queue_id=destination.id,
                status=TicketStatus.OPEN,
                language=effective.language if effective else None,
                language_form=effective.language_form if effective else None,
                script=effective.script if effective else None,
                category=effective.category if effective else None,
                urgency=effective.urgency if effective else None,
                operational_priority=(
                    decision.operational_priority if decision is not None else "normal"
                ),
                operational_priority_provisional=(
                    decision.operational_priority_provisional
                    if decision is not None
                    else False
                ),
                severity_review_status=(
                    "pending"
                    if decision is not None and decision.severity_review_required
                    else "not_required"
                ),
                initial_route_queue_id=destination.id,
                initial_routing_rule_id=(
                    decision.matched_rule_id if decision is not None else None
                ),
                initial_decision_reason_code=(
                    decision.reason_code if decision is not None else "unclassified"
                ),
                initial_decision_reason=(
                    decision.human_reason if decision is not None else "Initial intake."
                ),
                automatic_classification_succeeded=(
                    decision.automatic_classification_succeeded
                    if decision is not None
                    else None
                ),
                security_escalation=(
                    decision.security_escalation if decision is not None else None
                ),
                security_review_required=(
                    decision.security_review_required if decision is not None else None
                ),
            )
            session.add(ticket)
            try:
                session.flush()
            except IntegrityError as exc:
                raise _TicketNumberCollision from exc

            initialize_ticket_sla(ticket)
            message = self._create_message(
                session, ticket, intake, idempotency_key=idempotency_key
            )
            session.add(message)
            try:
                session.flush()
            except IntegrityError as exc:
                if idempotency_key is not None:
                    raise _IdempotencyCollision from exc
                raise
            if decision is not None and decision.raw is not None:
                session.add(
                    Prediction(
                        ticket_id=ticket.id,
                        language=decision.raw.language,
                        language_form=decision.raw.language_form,
                        script=decision.raw.script,
                        category=decision.raw.category,
                        urgency=decision.raw.urgency,
                        language_confidence=decision.raw.language_confidence,
                        category_confidence=decision.raw.category_confidence,
                        urgency_confidence=decision.raw.urgency_confidence,
                        urgency_scores=(
                            dict(decision.raw.urgency_scores)
                            if decision.raw.urgency_scores
                            else None
                        ),
                        model_version=decision.raw.model_version,
                    )
                )
            session.flush()
            return TicketCreationResult(ticket.id, ticket.ticket_number)

    def _classify_before_write(
        self, intake: TicketCreateInput
    ) -> ClassificationDecision:
        """Infer before opening the transaction that writes ticket state."""

        with self.session_factory() as session:
            queues = list(session.scalars(select(Queue)).all())
            rules = list(session.scalars(select(RoutingRule)).all())
        return decide(
            intake.subject,
            intake.body,
            queues=queues,
            rules=rules,
            classifier=self.classifier,
        )

    def _create_message(
        self,
        session: Session,
        ticket: Ticket,
        intake: TicketCreateInput,
        *,
        idempotency_key: str | None = None,
    ) -> Message:
        return Message(
            ticket_id=ticket.id,
            message_type=MessageType.CUSTOMER,
            author=str(intake.customer_email),
            body=intake.body,
            idempotency_key=idempotency_key,
        )

    def _find_idempotent_result(
        self, idempotency_key: str
    ) -> TicketCreationResult | None:
        with self.session_factory() as session:
            return self._find_idempotent_result_in_session(session, idempotency_key)

    @staticmethod
    def _find_idempotent_result_in_session(
        session: Session, idempotency_key: str
    ) -> TicketCreationResult | None:
        message = session.scalar(
            select(Message).where(
                Message.idempotency_key == idempotency_key,
                Message.message_type == MessageType.CUSTOMER,
            )
        )
        if message is None:
            return None
        ticket = session.get(Ticket, message.ticket_id)
        if ticket is None:
            return None
        return TicketCreationResult(ticket.id, ticket.ticket_number)


def create_ticket(
    session_factory: sessionmaker[Session],
    intake: TicketCreateInput,
    *,
    classifier: UnifiedClassifier | None = None,
    idempotency_key: str | None = None,
) -> TicketCreationResult:
    """Shared convenience entry point for all intake paths."""

    return TicketCreationService(session_factory, classifier=classifier).create(
        intake, idempotency_key=idempotency_key
    )
