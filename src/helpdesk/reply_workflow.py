"""Human-reviewed customer reply draft lifecycle.

This module deliberately owns workflow policy, not persistence models or routes.
The application supplies a transactional store and a controlled customer-message
transport at integration time.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from typing import Protocol

from helpdesk.reply_provider import ReplyGenerationRequest


class ReplyWorkflowError(ValueError):
    """A caller attempted an invalid lifecycle transition."""


class DraftNotFound(ReplyWorkflowError):
    pass


class UnsavedEditsError(ReplyWorkflowError):
    pass


class ApprovalRequired(ReplyWorkflowError):
    pass


class DuplicateReply(ReplyWorkflowError):
    """The same final customer-visible reply was already recorded."""


MAX_REPLY_TEXT_LENGTH = 10_000


@dataclass(frozen=True)
class ReplyDraft:
    id: str
    ticket_id: int
    text: str
    status: str
    version: int
    provider_id: str | None = None
    model_id: str | None = None
    provenance: Mapping[str, str] = field(default_factory=dict)
    approved_text: str | None = None
    failure_code: str | None = None
    failure_message: str | None = None
    failure_retryable: bool = False
    customer_visible: bool = False


@dataclass(frozen=True)
class RecordedReply:
    ticket_id: int
    text: str
    source: str
    idempotency_key: str


class ReplyDraftStore(Protocol):
    """Persistence seam; implementations must make each operation durable."""

    def get(self, draft_id: str) -> ReplyDraft | None: ...

    def save(self, draft: ReplyDraft) -> None: ...

    def has_reply(self, idempotency_key: str) -> bool: ...

    def record_reply(self, reply: RecordedReply) -> None: ...

    def transaction(self) -> AbstractContextManager[None]: ...


class CustomerReplyTransport(Protocol):
    """Controlled transport that records, but does not itself invent, text."""

    def record(
        self, ticket_id: int, text: str, *, source: str, idempotency_key: str
    ) -> None: ...


class ReplyProvider(Protocol):
    def generate(self, request: ReplyGenerationRequest): ...


class ReplyWorkflow:
    """Generate, review, approve, and record customer-visible replies safely."""

    def __init__(
        self,
        store: ReplyDraftStore,
        *,
        provider: ReplyProvider | None = None,
        transport: CustomerReplyTransport | None = None,
        on_persisted_reply: Callable[[RecordedReply], None] | None = None,
    ) -> None:
        self.store = store
        self.provider = provider
        self.transport = transport
        self.on_persisted_reply = on_persisted_reply

    def generate(
        self,
        *,
        draft_id: str,
        ticket_id: int,
        request: ReplyGenerationRequest,
    ) -> ReplyDraft:
        if self.provider is None:
            raise ReplyWorkflowError("reply provider is unavailable; use manual_reply")
        existing = self.store.get(draft_id)
        if existing is not None and existing.status == "edited":
            raise UnsavedEditsError("generation cannot overwrite unsaved edits")
        if existing is not None and existing.status in {
            "approved",
            "sent",
            "manual_sent",
            "discarded",
        }:
            raise ReplyWorkflowError("draft cannot be generated in its current state")
        result = self.provider.generate(request)
        provenance = {
            "provider_id": result.provider_id,
            "model_id": result.model_id,
            "language": request.customer_language,
            "language_form": request.language_form,
            "category": request.category,
            "urgency": request.urgency,
        }
        if result.draft_text is None:
            draft = ReplyDraft(
                id=draft_id,
                ticket_id=ticket_id,
                text="",
                status="provider_failed",
                version=existing.version + 1 if existing is not None else 1,
                provider_id=result.provider_id,
                model_id=result.model_id,
                provenance=provenance,
                failure_code=result.failure.code if result.failure else "unknown",
                failure_message=(
                    result.failure.message if result.failure else "Provider failed."
                ),
                failure_retryable=result.failure.retryable if result.failure else False,
            )
        else:
            draft = ReplyDraft(
                id=draft_id,
                ticket_id=ticket_id,
                text=result.draft_text,
                status="generated",
                version=existing.version + 1 if existing is not None else 1,
                provider_id=result.provider_id,
                model_id=result.model_id,
                provenance=provenance,
            )
        self.store.save(draft)
        return draft

    def regenerate(self, draft_id: str, request: ReplyGenerationRequest) -> ReplyDraft:
        current = self._get(draft_id)
        if current.status == "edited":
            raise UnsavedEditsError("regeneration cannot overwrite unsaved edits")
        if current.status in {"approved", "sent", "manual_sent", "discarded"}:
            raise ReplyWorkflowError("draft cannot be regenerated in its current state")
        return self.generate(
            draft_id=draft_id, ticket_id=current.ticket_id, request=request
        )

    def edit(self, draft_id: str, text: str) -> ReplyDraft:
        if not text.strip():
            raise ReplyWorkflowError("reply text must be non-empty")
        if len(text) > MAX_REPLY_TEXT_LENGTH:
            raise ReplyWorkflowError(
                f"reply text must be at most {MAX_REPLY_TEXT_LENGTH} characters"
            )
        current = self._get(draft_id)
        if current.status in {"discarded", "sent", "manual_sent"}:
            raise ReplyWorkflowError("draft is no longer editable")
        updated = replace(
            current,
            text=text,
            status="edited",
            version=current.version + 1,
            approved_text=None,
            customer_visible=False,
        )
        self.store.save(updated)
        return updated

    def discard(self, draft_id: str) -> ReplyDraft:
        current = self._get(draft_id)
        if current.status in {"sent", "manual_sent"}:
            raise ReplyWorkflowError("sent reply cannot be discarded")
        updated = replace(
            current,
            text="",
            status="discarded",
            version=current.version + 1,
            approved_text=None,
            customer_visible=False,
        )
        self.store.save(updated)
        return updated

    def approve(self, draft_id: str) -> ReplyDraft:
        current = self._get(draft_id)
        if current.status not in {"generated", "edited"} or not current.text:
            raise ApprovalRequired(
                "only a non-empty generated or edited draft can be approved"
            )
        updated = replace(
            current,
            status="approved",
            version=current.version + 1,
            approved_text=current.text,
            customer_visible=False,
        )
        self.store.save(updated)
        return updated

    def manual_reply(self, *, draft_id: str, ticket_id: int, text: str) -> ReplyDraft:
        if not text.strip():
            raise ReplyWorkflowError("manual reply text must be non-empty")
        if len(text) > MAX_REPLY_TEXT_LENGTH:
            raise ReplyWorkflowError(
                f"reply text must be at most {MAX_REPLY_TEXT_LENGTH} characters"
            )
        existing = self.store.get(draft_id)
        if existing is not None and existing.status in {
            "approved",
            "sent",
            "manual_sent",
        }:
            raise ReplyWorkflowError("draft cannot be replaced in its current state")
        draft = ReplyDraft(
            id=draft_id,
            ticket_id=ticket_id,
            text=text,
            status="manual",
            version=existing.version + 1 if existing is not None else 1,
            provenance={"source": "human"},
        )
        self.store.save(draft)
        return draft

    def send(self, draft_id: str) -> RecordedReply:
        current = self._get(draft_id)
        if current.status not in {"approved", "manual"}:
            raise ApprovalRequired("reply must be explicitly approved or manual")
        final_text = (
            current.approved_text if current.status == "approved" else current.text
        )
        if not final_text:
            raise ApprovalRequired("reply has no final text")
        source = "approved_draft" if current.status == "approved" else "manual"
        key = _idempotency_key(current.ticket_id, final_text, source)
        with self.store.transaction():
            if self.store.has_reply(key):
                raise DuplicateReply(
                    "identical customer-visible reply was already recorded"
                )
            if self.transport is None:
                raise ReplyWorkflowError("customer reply transport is unavailable")
            self.transport.record(
                current.ticket_id, final_text, source=source, idempotency_key=key
            )
            recorded = RecordedReply(current.ticket_id, final_text, source, key)
            self.store.record_reply(recorded)
            self.store.save(
                replace(
                    current,
                    status="sent" if source == "approved_draft" else "manual_sent",
                    version=current.version + 1,
                    customer_visible=True,
                )
            )
        if self.on_persisted_reply is not None:
            self.on_persisted_reply(recorded)
        return recorded

    def _get(self, draft_id: str) -> ReplyDraft:
        draft = self.store.get(draft_id)
        if draft is None:
            raise DraftNotFound(f"draft {draft_id!r} was not found")
        return draft


def _idempotency_key(ticket_id: int, text: str, source: str) -> str:
    digest = hashlib.sha256(f"{ticket_id}\0{source}\0{text}".encode()).hexdigest()
    return f"reply:{ticket_id}:{digest}"
