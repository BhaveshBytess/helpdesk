"""SQLAlchemy adapters for the reviewed reply workflow."""

from __future__ import annotations

import hashlib
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import db
from .models import (
    Message,
    MessageType,
    ReplyDraft,
    ReplyDraftEvent,
    Ticket,
)
from .models.base import utc_now
from .reply_workflow import RecordedReply
from .reply_workflow import ReplyDraft as WorkflowDraft

DEVELOPMENT_ACTOR = "development-actor"


class SqlAlchemyReplyDraftStore:
    """Durable store and controlled customer-message transport."""

    def __init__(
        self, factory: sessionmaker[Session], *, actor: str = DEVELOPMENT_ACTOR
    ):
        self.factory = factory
        self.actor = actor
        self._session: Session | None = None
        self._active_draft: WorkflowDraft | None = None

    @contextmanager
    def transaction(self) -> Iterator[None]:
        if self._session is not None:
            raise RuntimeError(
                "nested reply persistence transactions are not supported"
            )
        with db.session_scope(self.factory) as session:
            self._session = session
            try:
                yield
            finally:
                self._session = None

    def get(self, draft_id: str) -> WorkflowDraft | None:
        with self._using_session() as session:
            row = session.get(ReplyDraft, draft_id)
            draft = self._to_workflow(row) if row is not None else None
        self._active_draft = draft
        return draft

    def save(self, draft: WorkflowDraft) -> None:
        with self._using_session() as session:
            row = session.get(ReplyDraft, draft.id)
            if row is None:
                row = ReplyDraft(id=draft.id, ticket_id=draft.ticket_id)
                session.add(row)
            row.ticket_id = draft.ticket_id
            row.text = draft.text
            row.status = draft.status
            row.version = draft.version
            row.provider_id = draft.provider_id
            row.model_id = draft.model_id
            row.provenance = dict(draft.provenance)
            row.approved_text = draft.approved_text
            row.failure_code = draft.failure_code
            row.failure_message = draft.failure_message
            row.failure_retryable = draft.failure_retryable
            row.customer_visible = draft.customer_visible
            session.flush()
            session.add(
                ReplyDraftEvent(
                    draft_id=draft.id,
                    event_type=_event_type(draft.status),
                    actor=self.actor,
                    content_hash=_content_hash(draft.text),
                    provider_id=draft.provider_id,
                    model_id=draft.model_id,
                )
            )
        self._active_draft = draft

    def has_reply(self, idempotency_key: str) -> bool:
        with self._using_session() as session:
            return (
                session.scalar(
                    select(Message.id).where(Message.idempotency_key == idempotency_key)
                )
                is not None
            )

    def record_reply(self, reply: RecordedReply) -> None:
        """Verify that the controlled transport recorded the exact reply."""

        with self._using_session() as session:
            message = session.scalar(
                select(Message).where(
                    Message.idempotency_key == reply.idempotency_key,
                    Message.ticket_id == reply.ticket_id,
                    Message.body == reply.text,
                )
            )
            if message is None:
                raise RuntimeError("customer reply was not recorded transactionally")

    def record(
        self,
        ticket_id: int,
        text: str,
        *,
        source: str,
        idempotency_key: str,
    ) -> None:
        """Record exactly the approved text as a customer-visible reply."""

        if self._active_draft is None or self._active_draft.ticket_id != ticket_id:
            raise RuntimeError("reply draft context is unavailable")
        with self._using_session() as session:
            ticket = session.get(Ticket, ticket_id)
            if ticket is None:
                raise RuntimeError("ticket was not found")
            created_at = utc_now()
            message = Message(
                ticket_id=ticket_id,
                reply_draft_id=self._active_draft.id,
                message_type=MessageType.REPLY,
                author=self.actor,
                body=text,
                provenance="ai_assisted" if source == "approved_draft" else "manual",
                provider_id=self._active_draft.provider_id,
                model_id=self._active_draft.model_id,
                idempotency_key=idempotency_key,
                created_at=created_at,
            )
            session.add(message)
            session.flush()
            if ticket.first_response_at is None:
                ticket.first_response_at = created_at

    @contextmanager
    def _using_session(self) -> Iterator[Session]:
        if self._session is not None:
            yield self._session
            return
        with db.session_scope(self.factory) as session:
            yield session

    @staticmethod
    def _to_workflow(row: ReplyDraft) -> WorkflowDraft:
        return WorkflowDraft(
            id=row.id,
            ticket_id=row.ticket_id,
            text=row.text,
            status=row.status,
            version=row.version,
            provider_id=row.provider_id,
            model_id=row.model_id,
            provenance=dict(row.provenance or {}),
            approved_text=row.approved_text,
            failure_code=row.failure_code,
            failure_message=row.failure_message,
            failure_retryable=row.failure_retryable,
            customer_visible=row.customer_visible,
        )


def _content_hash(text: str) -> str | None:
    if not text:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _event_type(status: str) -> str:
    return {
        "generated": "generated",
        "provider_failed": "provider_failed",
        "edited": "edited",
        "approved": "approved",
        "discarded": "discarded",
        "manual": "manual_composed",
        "sent": "sent",
        "manual_sent": "sent",
    }.get(status, status)
