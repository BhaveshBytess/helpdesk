from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    event,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, UTCDateTime, utc_now
from .enums import (
    Category,
    IntakeSource,
    Language,
    LanguageForm,
    MessageType,
    Script,
    TicketStatus,
    Urgency,
)


def enum_column(enum_type: type[Any]) -> SAEnum:
    return SAEnum(
        enum_type,
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        values_callable=lambda enum: [member.value for member in enum],
    )


class Queue(Base):
    __tablename__ = "queues"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    tickets: Mapped[list["Ticket"]] = relationship(
        back_populates="queue",
        passive_deletes=True,
        foreign_keys="Ticket.queue_id",
    )
    routing_rules: Mapped[list["RoutingRule"]] = relationship(
        back_populates="queue", passive_deletes=True
    )


class ApplicationSettings(Base):
    """One persisted, non-secret administrator configuration snapshot."""

    __tablename__ = "application_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    values: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    updated_at: Mapped[Any] = mapped_column(UTCDateTime(), nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(320), nullable=True)


class Ticket(Base):
    __tablename__ = "tickets"
    __table_args__ = (
        UniqueConstraint("ticket_number", name="uq_tickets_ticket_number"),
        UniqueConstraint("sample_ref", name="uq_tickets_sample_ref"),
        Index("ix_tickets_queue_id", "queue_id"),
        Index("ix_tickets_status", "status"),
        Index("ix_tickets_severity_review_status", "severity_review_status"),
        Index("ix_tickets_operational_priority", "operational_priority"),
        Index("ix_tickets_first_response_deadline", "first_response_deadline"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_number: Mapped[str] = mapped_column(String(64), nullable=False)
    customer_name: Mapped[str] = mapped_column(String(200), nullable=False)
    customer_email: Mapped[str] = mapped_column(String(320), nullable=False)
    subject: Mapped[str] = mapped_column(String(300), nullable=False)
    source: Mapped[IntakeSource] = mapped_column(
        enum_column(IntakeSource), nullable=False
    )
    sample_ref: Mapped[str | None] = mapped_column(String(160), nullable=True)
    queue_id: Mapped[int] = mapped_column(ForeignKey("queues.id"), nullable=False)
    queue: Mapped[Queue] = relationship(
        back_populates="tickets", foreign_keys=[queue_id]
    )
    initial_route_queue_id: Mapped[int | None] = mapped_column(
        ForeignKey("queues.id"), nullable=True
    )
    initial_routing_rule_id: Mapped[int | None] = mapped_column(
        ForeignKey("routing_rules.id"), nullable=True
    )
    initial_decision_reason_code: Mapped[str | None] = mapped_column(
        String(80), nullable=True
    )
    initial_decision_reason: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )
    automatic_classification_succeeded: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True
    )
    security_escalation: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    security_review_required: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True
    )
    status: Mapped[TicketStatus] = mapped_column(
        enum_column(TicketStatus), nullable=False, default=TicketStatus.OPEN
    )
    urgency: Mapped[Urgency] = mapped_column(enum_column(Urgency), nullable=True)
    operational_priority: Mapped[str] = mapped_column(
        String(16), nullable=False, default="normal"
    )
    operational_priority_provisional: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    severity_review_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="not_required"
    )
    first_response_deadline: Mapped[Any | None] = mapped_column(
        UTCDateTime(), nullable=True
    )
    first_response_at: Mapped[Any | None] = mapped_column(UTCDateTime(), nullable=True)
    severity_review_deadline: Mapped[Any | None] = mapped_column(
        UTCDateTime(), nullable=True
    )
    language: Mapped[Language | None] = mapped_column(
        enum_column(Language), nullable=True
    )
    language_form: Mapped[LanguageForm | None] = mapped_column(
        enum_column(LanguageForm), nullable=True
    )
    script: Mapped[Script | None] = mapped_column(enum_column(Script), nullable=True)
    category: Mapped[Category | None] = mapped_column(
        enum_column(Category), nullable=True
    )
    created_at: Mapped[Any] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )
    updated_at: Mapped[Any] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now, onupdate=utc_now
    )
    messages: Mapped[list["Message"]] = relationship(
        back_populates="ticket", passive_deletes=True
    )
    predictions: Mapped[list["Prediction"]] = relationship(
        back_populates="ticket", passive_deletes=True
    )
    corrections: Mapped[list["Correction"]] = relationship(
        back_populates="ticket", passive_deletes=True
    )
    status_events: Mapped[list["TicketStatusEvent"]] = relationship(
        back_populates="ticket", passive_deletes=True
    )
    reply_drafts: Mapped[list["ReplyDraft"]] = relationship(
        back_populates="ticket", passive_deletes=True
    )


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_ticket_id", "ticket_id"),
        UniqueConstraint("idempotency_key", name="uq_messages_idempotency_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), nullable=False)
    ticket: Mapped[Ticket] = relationship(back_populates="messages")
    reply_draft_id: Mapped[str | None] = mapped_column(
        ForeignKey("reply_drafts.id"), nullable=True
    )
    reply_draft: Mapped["ReplyDraft | None"] = relationship(back_populates="messages")
    message_type: Mapped[MessageType] = mapped_column(
        enum_column(MessageType), nullable=False
    )
    author: Mapped[str] = mapped_column(String(320), nullable=False)
    body: Mapped[str] = mapped_column(String, nullable=False)
    provenance: Mapped[str | None] = mapped_column(String(24), nullable=True)
    provider_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    model_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_at: Mapped[Any] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )


class Prediction(Base):
    __tablename__ = "predictions"
    __table_args__ = (
        Index("ix_predictions_ticket_id", "ticket_id"),
        CheckConstraint(
            "language_confidence >= 0 AND language_confidence <= 1",
            name="ck_predictions_language_confidence",
        ),
        CheckConstraint(
            "category_confidence >= 0 AND category_confidence <= 1",
            name="ck_predictions_category_confidence",
        ),
        CheckConstraint(
            "urgency_confidence >= 0 AND urgency_confidence <= 1",
            name="ck_predictions_urgency_confidence",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), nullable=False)
    ticket: Mapped[Ticket] = relationship(back_populates="predictions")
    language: Mapped[Language] = mapped_column(enum_column(Language), nullable=False)
    language_form: Mapped[LanguageForm] = mapped_column(
        enum_column(LanguageForm), nullable=False
    )
    script: Mapped[Script] = mapped_column(enum_column(Script), nullable=False)
    category: Mapped[Category] = mapped_column(enum_column(Category), nullable=False)
    urgency: Mapped[Urgency] = mapped_column(enum_column(Urgency), nullable=False)
    language_confidence: Mapped[float] = mapped_column(nullable=False)
    category_confidence: Mapped[float] = mapped_column(nullable=False)
    urgency_confidence: Mapped[float] = mapped_column(nullable=False)
    urgency_scores: Mapped[dict[str, float] | None] = mapped_column(JSON, nullable=True)
    model_version: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[Any] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )


@event.listens_for(Prediction, "before_update")
def _reject_prediction_update(
    mapper: object, connection: object, target: Prediction
) -> None:
    """Keep raw prediction evidence append-only inside the ORM boundary."""

    raise ValueError("Prediction records are append-only")


@event.listens_for(Prediction, "before_delete")
def _reject_prediction_delete(
    mapper: object, connection: object, target: Prediction
) -> None:
    """Prevent application services from deleting raw prediction evidence."""

    raise ValueError("Prediction records are append-only")


class ReplyDraft(Base):
    __tablename__ = "reply_drafts"
    __table_args__ = (
        Index("ix_reply_drafts_ticket_id", "ticket_id"),
        Index("ix_reply_drafts_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), nullable=False)
    ticket: Mapped[Ticket] = relationship(back_populates="reply_drafts")
    text: Mapped[str] = mapped_column(String, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    provider_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    model_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    provenance: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False)
    approved_text: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    failure_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    failure_retryable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    customer_visible: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    created_at: Mapped[Any] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )
    updated_at: Mapped[Any] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now, onupdate=utc_now
    )
    events: Mapped[list["ReplyDraftEvent"]] = relationship(
        back_populates="draft", passive_deletes=True
    )
    messages: Mapped[list[Message]] = relationship(
        back_populates="reply_draft", passive_deletes=True
    )


class ReplyDraftEvent(Base):
    __tablename__ = "reply_draft_events"
    __table_args__ = (Index("ix_reply_draft_events_draft_id", "draft_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    draft_id: Mapped[str] = mapped_column(ForeignKey("reply_drafts.id"), nullable=False)
    draft: Mapped[ReplyDraft] = relationship(back_populates="events")
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor: Mapped[str] = mapped_column(String(320), nullable=False)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    model_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[Any] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )


class RoutingRule(Base):
    __tablename__ = "routing_rules"
    __table_args__ = (Index("ix_routing_rules_priority", "priority"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    conditions: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    queue_id: Mapped[int] = mapped_column(ForeignKey("queues.id"), nullable=False)
    queue: Mapped[Queue] = relationship(back_populates="routing_rules")


class Correction(Base):
    __tablename__ = "corrections"
    __table_args__ = (Index("ix_corrections_ticket_id", "ticket_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), nullable=False)
    ticket: Mapped[Ticket] = relationship(back_populates="corrections")
    actor: Mapped[str] = mapped_column(String(320), nullable=False)
    previous_values: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    corrected_values: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    event_type: Mapped[str] = mapped_column(
        String(40), nullable=False, default="classification"
    )
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    created_at: Mapped[Any] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )


class TicketStatusEvent(Base):
    __tablename__ = "ticket_status_events"
    __table_args__ = (
        Index(
            "ix_ticket_status_events_ticket_created",
            "ticket_id",
            "created_at",
            "id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), nullable=False)
    ticket: Mapped[Ticket] = relationship(back_populates="status_events")
    previous_status: Mapped[TicketStatus] = mapped_column(
        enum_column(TicketStatus), nullable=False
    )
    new_status: Mapped[TicketStatus] = mapped_column(
        enum_column(TicketStatus), nullable=False
    )
    actor: Mapped[str] = mapped_column(String(320), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    created_at: Mapped[Any] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_created_at", "created_at"),
        Index("ix_audit_events_entity", "entity_type", "entity_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor: Mapped[str] = mapped_column(String(320), nullable=False)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[Any] = mapped_column(
        UTCDateTime(), nullable=False, default=utc_now
    )
