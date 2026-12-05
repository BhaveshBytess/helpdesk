from contextlib import contextmanager

import pytest

from helpdesk.reply_provider import (
    ConversationTurn,
    ProviderFailure,
    ReplyGenerationRequest,
    ReplyGenerationResult,
)
from helpdesk.reply_workflow import (
    ApprovalRequired,
    DuplicateReply,
    ReplyWorkflow,
    UnsavedEditsError,
)


class Store:
    def __init__(self):
        self.drafts = {}
        self.replies = {}
        self.transactions = 0

    def get(self, draft_id):
        return self.drafts.get(draft_id)

    def save(self, draft):
        self.drafts[draft.id] = draft

    def has_reply(self, key):
        return key in self.replies

    def record_reply(self, reply):
        self.replies[reply.idempotency_key] = reply

    @contextmanager
    def transaction(self):
        self.transactions += 1
        yield


class Provider:
    def __init__(self, result):
        self.result = result
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        return self.result


class Transport:
    def __init__(self):
        self.calls = []

    def record(self, ticket_id, text, *, source, idempotency_key):
        self.calls.append((ticket_id, text, source, idempotency_key))


def request():
    return ReplyGenerationRequest(
        trusted_instructions="Be concise and helpful.",
        customer_language="bn",
        language_form="banglish",
        subject="Account access",
        conversation_history=(ConversationTurn("customer", "Amar login hocche na."),),
        category="account",
        urgency="high",
    )


def successful_provider(text="Try resetting your password from the sign-in page."):
    return Provider(
        ReplyGenerationResult(
            text,
            "provider-a",
            "model-a",
            2.0,
        )
    )


def test_generation_is_unapproved_and_provenance_is_preserved():
    store = Store()
    provider = successful_provider()
    draft = ReplyWorkflow(store, provider=provider).generate(
        draft_id="d1", ticket_id=7, request=request()
    )

    assert draft.status == "generated"
    assert draft.customer_visible is False
    assert draft.provenance["language_form"] == "banglish"
    assert draft.provenance["urgency"] == "high"


def test_provider_failure_has_no_fake_text_and_is_retryable_metadata():
    result = ReplyGenerationResult(
        None,
        "provider-a",
        "model-a",
        1.0,
        ProviderFailure("timeout", "Provider request timed out.", True),
    )
    draft = ReplyWorkflow(Store(), provider=Provider(result)).generate(
        draft_id="d1", ticket_id=7, request=request()
    )

    assert draft.status == "provider_failed"
    assert draft.text == ""
    assert draft.failure_code == "timeout"
    assert draft.failure_retryable is True
    assert draft.provider_id == "provider-a"
    assert draft.model_id == "model-a"


def test_edit_then_regenerate_never_overwrites_unsaved_edits():
    store = Store()
    workflow = ReplyWorkflow(store, provider=successful_provider())
    workflow.generate(draft_id="d1", ticket_id=7, request=request())
    workflow.edit("d1", "Human wording preserved.")

    with pytest.raises(UnsavedEditsError):
        workflow.regenerate("d1", request())
    assert store.get("d1").text == "Human wording preserved."


def test_editing_approved_draft_invalidates_approval():
    store = Store()
    workflow = ReplyWorkflow(store, provider=successful_provider())
    workflow.generate(draft_id="d1", ticket_id=7, request=request())
    workflow.approve("d1")
    edited = workflow.edit("d1", "Corrected final wording.")

    assert edited.status == "edited"
    assert edited.approved_text is None
    with pytest.raises(ApprovalRequired):
        workflow.send("d1")


def test_unapproved_draft_cannot_send_and_sla_callback_waits_for_persistence():
    store, transport, callbacks = Store(), Transport(), []
    workflow = ReplyWorkflow(
        store,
        provider=successful_provider(),
        transport=transport,
        on_persisted_reply=callbacks.append,
    )
    workflow.generate(draft_id="d1", ticket_id=7, request=request())

    with pytest.raises(ApprovalRequired):
        workflow.send("d1")
    assert not transport.calls
    assert not callbacks


def test_send_records_exact_approved_text_then_calls_sla_callback():
    store, transport, callbacks = Store(), Transport(), []
    workflow = ReplyWorkflow(
        store,
        provider=successful_provider("Generated text."),
        transport=transport,
        on_persisted_reply=callbacks.append,
    )
    workflow.generate(draft_id="d1", ticket_id=7, request=request())
    workflow.edit("d1", "Exact human-approved text.")
    workflow.approve("d1")
    recorded = workflow.send("d1")

    assert recorded.text == "Exact human-approved text."
    assert transport.calls[0][1] == recorded.text
    assert store.get("d1").status == "sent"
    assert callbacks == [recorded]


def test_duplicate_protection_blocks_second_customer_visible_record():
    store, transport = Store(), Transport()
    workflow = ReplyWorkflow(store, provider=None, transport=transport)
    workflow.manual_reply(draft_id="d1", ticket_id=7, text="Manual response.")
    workflow.send("d1")
    workflow.manual_reply(draft_id="d2", ticket_id=7, text="Manual response.")

    with pytest.raises(DuplicateReply):
        workflow.send("d2")
    assert len(transport.calls) == 1


def test_manual_reply_works_without_provider():
    store, transport = Store(), Transport()
    workflow = ReplyWorkflow(store, provider=None, transport=transport)
    draft = workflow.manual_reply(
        draft_id="manual-1", ticket_id=22, text="A human response."
    )

    assert draft.status == "manual"
    assert workflow.send("manual-1").source == "manual"


def test_discarded_draft_is_never_customer_visible():
    store = Store()
    workflow = ReplyWorkflow(store, provider=successful_provider())
    workflow.generate(draft_id="d1", ticket_id=7, request=request())
    discarded = workflow.discard("d1")

    assert discarded.status == "discarded"
    assert discarded.customer_visible is False
    assert discarded.text == ""
