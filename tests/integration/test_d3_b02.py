from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from helpdesk.app import app
from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import (
    IntakeSource,
    Message,
    MessageType,
    Queue,
    ReplyDraft,
    ReplyDraftEvent,
    Ticket,
    TicketStatus,
)
from helpdesk.reply_provider import ProviderFailure, ReplyGenerationResult
from helpdesk.sla_persistence import initialize_ticket_sla
from helpdesk.web import get_session_factory
from tests.integration.auth_helpers import login_as_admin

UTC = timezone.utc
CREATED = datetime.now(UTC) - timedelta(hours=1)


class ControlledProvider:
    def generate(self, request):
        return ReplyGenerationResult(
            draft_text="Controlled draft in the customer's language.",
            provider_id="controlled-test",
            model_id="controlled-model",
            latency_ms=1.0,
        )


class RetryableFailureProvider:
    def __init__(self):
        self.calls = 0

    def generate(self, request):
        self.calls += 1
        return ReplyGenerationResult(
            draft_text=None,
            provider_id="controlled-test",
            model_id="controlled-model",
            latency_ms=1.0,
            failure=ProviderFailure(
                code="timeout",
                message="Controlled provider timeout.",
                retryable=True,
            ),
        )


@pytest.fixture
def application(tmp_path: Path, monkeypatch):
    engine = create_db_engine(tmp_path / "d3-b02.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        queue = Queue(slug="triage", name="Triage")
        session.add(queue)
        session.flush()
        ticket = Ticket(
            ticket_number="HD-D3B02",
            customer_name="Customer",
            customer_email="customer@example.com",
            subject="Account question",
            source=IntakeSource.WEB,
            queue_id=queue.id,
            status=TicketStatus.OPEN,
            created_at=CREATED,
        )
        session.add(ticket)
        session.flush()
        initialize_ticket_sla(ticket)
    monkeypatch.setattr("helpdesk.web._session_factory", factory)
    app.dependency_overrides[get_session_factory] = lambda: factory
    with TestClient(app) as client:
        login_as_admin(client, factory)
        yield client, factory, monkeypatch
    app.dependency_overrides.clear()
    engine.dispose()


def test_sla_is_initialized_from_creation_and_internal_note_does_not_satisfy(
    application,
):
    client, factory, _ = application

    response = client.get("/agent/tickets/HD-D3B02")
    assert response.status_code == 200
    assert "Awaiting first response" in response.text
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket.first_response_deadline == CREATED + timedelta(hours=24)
        assert ticket.first_response_at is None

    note = client.post(
        "/agent/tickets/HD-D3B02/notes",
        data={"body": "Private investigation note"},
        follow_redirects=False,
    )
    assert note.status_code == 303
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket.first_response_at is None
        assert (
            session.scalar(
                select(Message).where(Message.message_type == MessageType.REPLY)
            )
            is None
        )


def test_controlled_generated_draft_requires_edit_and_approval_before_send(application):
    client, factory, monkeypatch = application
    monkeypatch.setattr(
        "helpdesk.tickets.replies.configured_reply_provider",
        lambda: (ControlledProvider(), None),
    )

    generated = client.post(
        "/agent/tickets/HD-D3B02/reply-drafts",
        data={},
        follow_redirects=False,
    )
    assert generated.status_code == 303
    detail = client.get("/agent/tickets/HD-D3B02")
    assert detail.status_code == 200
    for expected in (
        "Approve exact text",
        "Regenerate",
        "Generated text is always a draft",
        "Recording a reply does not send email",
    ):
        assert expected in detail.text
    assert "Record customer-visible reply" not in detail.text
    with session_scope(factory) as session:
        draft = session.scalar(select(ReplyDraft))
        assert draft.status == "generated"
        draft_id = draft.id

    unapproved = client.post(
        f"/agent/reply-drafts/{draft_id}/send",
        data={},
    )
    assert unapproved.status_code == 422
    assert "must be explicitly approved" in unapproved.text

    edited = client.post(
        f"/agent/reply-drafts/{draft_id}/edit",
        data={"body": "Exact approved customer reply."},
        follow_redirects=False,
    )
    assert edited.status_code == 303
    approved = client.post(
        f"/agent/reply-drafts/{draft_id}/approve",
        data={},
        follow_redirects=False,
    )
    assert approved.status_code == 303
    detail = client.get("/agent/tickets/HD-D3B02")
    assert "Record customer-visible reply" in detail.text
    sent = client.post(
        f"/agent/reply-drafts/{draft_id}/send",
        data={},
        follow_redirects=False,
    )
    assert sent.status_code == 303

    with session_scope(factory) as session:
        draft = session.get(ReplyDraft, draft_id)
        reply = session.scalar(
            select(Message).where(Message.message_type == MessageType.REPLY)
        )
        ticket = session.scalar(select(Ticket))
        events = session.scalars(
            select(ReplyDraftEvent).where(ReplyDraftEvent.draft_id == draft_id)
        ).all()
        assert draft.status == "sent"
        assert reply.body == "Exact approved customer reply."
        assert reply.provenance == "ai_assisted"
        assert reply.provider_id == "controlled-test"
        assert reply.model_id == "controlled-model"
        assert ticket.first_response_at == reply.created_at
        assert {event.event_type for event in events} >= {
            "generated",
            "edited",
            "approved",
            "sent",
        }


def test_manual_reply_fallback_works_when_provider_is_unavailable(application):
    client, factory, monkeypatch = application
    monkeypatch.setattr(
        "helpdesk.tickets.replies.configured_reply_provider",
        lambda: (None, "Reply provider endpoint and model are required."),
    )
    unavailable = client.post(
        "/agent/tickets/HD-D3B02/reply-drafts",
        data={},
    )
    assert unavailable.status_code == 503
    assert "unavailable" in unavailable.text

    manual = client.post(
        "/agent/tickets/HD-D3B02/manual-reply",
        data={"body": "Manual response without an AI provider."},
        follow_redirects=False,
    )
    assert manual.status_code == 303
    with session_scope(factory) as session:
        draft = session.scalar(select(ReplyDraft))
        draft_id = draft.id
        assert draft.status == "manual"

    sent = client.post(
        f"/agent/reply-drafts/{draft_id}/send",
        data={},
        follow_redirects=False,
    )
    assert sent.status_code == 303
    with session_scope(factory) as session:
        reply = session.scalar(
            select(Message).where(Message.message_type == MessageType.REPLY)
        )
        assert reply.provenance == "manual"
        assert reply.body == "Manual response without an AI provider."


def test_retryable_provider_failure_requires_csrf_and_authorization(application):
    client, factory, monkeypatch = application
    provider = RetryableFailureProvider()
    monkeypatch.setattr(
        "helpdesk.tickets.replies.configured_reply_provider",
        lambda: (provider, None),
    )
    generated = client.post(
        "/agent/tickets/HD-D3B02/reply-drafts",
        data={},
        follow_redirects=False,
    )
    assert generated.status_code == 303
    with session_scope(factory) as session:
        draft = session.scalar(select(ReplyDraft))
        assert draft is not None
        draft_id = draft.id
        before_version = draft.version

    detail = client.get("/agent/tickets/HD-D3B02")
    retry_form = detail.text[
        detail.text.index(f'action="/agent/reply-drafts/{draft_id}/regenerate"') :
    ]
    assert 'name="csrf_token"' in retry_form.split("</form>", 1)[0]

    token = client.headers["X-CSRF-Token"]
    client.headers.pop("X-CSRF-Token", None)
    missing = client.post(
        f"/agent/reply-drafts/{draft_id}/regenerate",
        data={},
        follow_redirects=False,
    )
    assert missing.status_code == 403

    client.headers["X-CSRF-Token"] = "invalid-token"
    invalid = client.post(
        f"/agent/reply-drafts/{draft_id}/regenerate",
        data={},
        follow_redirects=False,
    )
    assert invalid.status_code == 403

    client.headers["X-CSRF-Token"] = token
    valid = client.post(
        f"/agent/reply-drafts/{draft_id}/regenerate",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert valid.status_code == 303
    assert provider.calls == 2

    with session_scope(factory) as session:
        draft = session.get(ReplyDraft, draft_id)
        assert draft is not None
        assert draft.version == before_version + 1

    get_response = client.get(
        f"/agent/reply-drafts/{draft_id}/regenerate",
        follow_redirects=False,
    )
    assert get_response.status_code == 405
    assert provider.calls == 2

    with TestClient(app) as anonymous:
        anonymous_csrf = anonymous.get("/").cookies.get("csrf_token")
        assert anonymous_csrf
        unauthorized = anonymous.post(
            f"/agent/reply-drafts/{draft_id}/regenerate",
            data={"csrf_token": anonymous_csrf},
            headers={"X-CSRF-Token": anonymous_csrf},
            follow_redirects=False,
        )
    assert unauthorized.status_code == 303
    assert "/login" in unauthorized.headers["location"]


def test_duplicate_manual_content_is_not_recorded_twice(application):
    client, factory, _ = application
    first = client.post(
        "/agent/tickets/HD-D3B02/manual-reply",
        data={"body": "Same manual response."},
        follow_redirects=False,
    )
    assert first.status_code == 303
    second = client.post(
        "/agent/tickets/HD-D3B02/manual-reply",
        data={"body": "Same manual response."},
        follow_redirects=False,
    )
    assert second.status_code == 303
    with session_scope(factory) as session:
        drafts = session.scalars(select(ReplyDraft)).all()
        first_id, second_id = [draft.id for draft in drafts]
    assert (
        client.post(
            f"/agent/reply-drafts/{first_id}/send", data={}, follow_redirects=False
        ).status_code
        == 303
    )
    duplicate = client.post(f"/agent/reply-drafts/{second_id}/send", data={})
    assert duplicate.status_code == 422
    assert "already recorded" in duplicate.text
    with session_scope(factory) as session:
        assert (
            session.scalar(
                select(Message.id).where(Message.message_type == MessageType.REPLY)
            )
            is not None
        )
        assert (
            len(
                session.scalars(
                    select(Message).where(Message.message_type == MessageType.REPLY)
                ).all()
            )
            == 1
        )


def test_status_reopen_and_correction_do_not_extend_response_deadline(application):
    client, factory, _ = application
    with session_scope(factory) as session:
        established = session.scalar(select(Ticket)).first_response_deadline

    for requested, extra in (
        ("pending", {}),
        ("resolved", {}),
        ("closed", {}),
        ("open", {"reopen": "true"}),
    ):
        response = client.post(
            "/agent/tickets/HD-D3B02/status",
            data={"status": requested, "reason": "Lifecycle test", **extra},
            follow_redirects=False,
        )
        assert response.status_code == 303

    corrected = client.post(
        "/agent/tickets/HD-D3B02/corrections",
        data={"urgency": "high", "reason": "Agent severity review"},
        follow_redirects=False,
    )
    assert corrected.status_code == 303
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket.first_response_deadline == min(
            established, CREATED + timedelta(hours=4)
        )
        assert ticket.first_response_at is None
