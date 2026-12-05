from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from helpdesk.corrections import CorrectionService
from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import (
    Category,
    Correction,
    IntakeSource,
    Language,
    LanguageForm,
    Message,
    MessageType,
    Prediction,
    Queue,
    Script,
    Ticket,
    TicketStatus,
    Urgency,
)
from helpdesk.request_security import _csrf_manager
from helpdesk.security import CSRF_COOKIE_NAME
from helpdesk.tickets.corrections import router as corrections_router
from helpdesk.tickets.queue_view import router as queue_router
from helpdesk.web import get_session_factory


@pytest.fixture
def workspace_app(tmp_path: Path):
    engine = create_db_engine(tmp_path / "workspace.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        session.add_all(
            [
                Queue(slug="billing", name="Billing"),
                Queue(slug="technical", name="Technical"),
                Queue(slug="triage", name="Triage"),
            ]
        )
    app = FastAPI()
    app.include_router(queue_router)
    app.include_router(corrections_router)
    app.dependency_overrides[get_session_factory] = lambda: factory
    yield app, factory
    engine.dispose()


async def get_page(app, path):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        return await client.get(path)


async def post_page(app, path, data):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        token = _csrf_manager().issue()
        client.cookies.set(CSRF_COOKIE_NAME, token)
        return await client.post(
            path,
            data={**data, "csrf_token": token},
            follow_redirects=False,
        )


def add_ticket(
    factory,
    *,
    number,
    queue_slug="technical",
    subject,
    status,
    created_at,
    severity_review_status="pending",
    model_version="workspace-test",
):
    with session_scope(factory) as session:
        queue = session.scalar(select(Queue).where(Queue.slug == queue_slug))
        ticket = Ticket(
            ticket_number=number,
            customer_name="Asha Customer",
            customer_email="asha@example.com",
            subject=subject,
            source=IntakeSource.WEB,
            queue_id=queue.id,
            status=status,
            language=Language.EN,
            language_form=LanguageForm.ENGLISH,
            script=Script.LATIN,
            category=Category.TECHNICAL,
            urgency=Urgency.URGENT,
            operational_priority="urgent",
            severity_review_status=severity_review_status,
            initial_route_queue_id=queue.id,
            initial_decision_reason_code="matched_rule",
            initial_decision_reason="Initial technical route",
            automatic_classification_succeeded=True,
            created_at=created_at,
            updated_at=created_at,
        )
        session.add(ticket)
        session.flush()
        session.add(
            Message(
                ticket_id=ticket.id,
                message_type=MessageType.CUSTOMER,
                author="asha@example.com",
                body="Customer <needs> help.",
                created_at=created_at,
            )
        )
        session.add(
            Prediction(
                ticket_id=ticket.id,
                language=Language.EN,
                language_form=LanguageForm.ENGLISH,
                script=Script.LATIN,
                category=Category.TECHNICAL,
                urgency=Urgency.URGENT,
                language_confidence=0.99,
                category_confidence=0.91,
                urgency_confidence=0.88,
                urgency_scores={"urgent": 0.88},
                model_version=model_version,
                created_at=created_at,
            )
        )


@pytest.mark.anyio
async def test_workspace_filters_search_priority_and_preserves_navigation(
    workspace_app,
):
    app, factory = workspace_app
    now = datetime.now(timezone.utc)
    add_ticket(
        factory,
        number="HD-PENDING",
        subject="Needle subject",
        status=TicketStatus.OPEN,
        created_at=now - timedelta(minutes=2),
    )
    add_ticket(
        factory,
        number="HD-OTHER",
        subject="Other subject",
        status=TicketStatus.RESOLVED,
        created_at=now,
    )

    response = await get_page(
        app,
        "/agent/queues?queue=technical&status=open&severity=pending"
        "&urgency=urgent&operational_priority=urgent&search=Needle",
    )

    assert response.status_code == 200
    assert "HD-PENDING" in response.text
    assert "HD-OTHER" not in response.text
    assert "queue=technical" in response.text
    assert "status=open" in response.text
    assert "severity=pending" in response.text
    assert "search=Needle" in response.text


@pytest.mark.anyio
async def test_workspace_pagination_is_bounded_and_priority_order_is_deterministic(
    workspace_app,
):
    app, factory = workspace_app
    now = datetime.now(timezone.utc)
    add_ticket(
        factory,
        number="HD-NORMAL",
        subject="Normal",
        status=TicketStatus.OPEN,
        created_at=now,
        severity_review_status="not_required",
    )
    add_ticket(
        factory,
        number="HD-PENDING-FIRST",
        subject="Pending first",
        status=TicketStatus.OPEN,
        created_at=now - timedelta(days=1),
    )
    response = await get_page(app, "/agent/queues?queue=technical&page=1&page_size=1")

    assert response.status_code == 200
    assert "HD-PENDING-FIRST" in response.text
    assert "HD-NORMAL" not in response.text
    assert "page_size=1" in response.text


@pytest.mark.anyio
async def test_workspace_presentation_exposes_accessible_ticket_state(workspace_app):
    app, factory = workspace_app
    add_ticket(
        factory,
        number="HD-PRESENTATION",
        subject="Readable inbox row",
        status=TicketStatus.OPEN,
        created_at=datetime.now(timezone.utc),
    )

    response = await get_page(app, "/agent/queues?queue=technical")

    assert response.status_code == 200
    for expected in (
        'aria-label="Filter agent inbox"',
        'aria-current="page"',
        'data-label="First-response SLA"',
        'class="status-chip status-open"',
        'class="review-chip review-pending"',
        'class="sla-chip sla-on-track"',
        "Pending severity reviews appear first",
    ):
        assert expected in response.text


@pytest.mark.anyio
async def test_detail_has_identity_thread_evidence_history_and_safe_note(workspace_app):
    app, factory = workspace_app
    add_ticket(
        factory,
        number="HD-DETAIL",
        subject="Account subject",
        status=TicketStatus.OPEN,
        created_at=datetime.now(timezone.utc),
    )
    CorrectionService(factory).correct(
        "HD-DETAIL", destination_queue="billing", reason="Billing owns this"
    )

    response = await get_page(
        app, "/agent/tickets/HD-DETAIL?back=/agent/queues?queue=technical"
    )

    assert response.status_code == 200
    for expected in (
        "Asha Customer",
        "asha@example.com",
        "Account subject",
        "Billing",
        "Customer",
        "workspace-test",
        "Initial technical route",
        "reroute",
        "Billing owns this",
        "99.0%",
        "91.0%",
        "88.0%",
        "Urgent 88.0%",
        "Show exact value",
        "Show exact vector",
        'title="Exact model version: workspace-test"',
    ):
        assert expected in response.text
    assert '<details class="raw-evidence">' in response.text
    assert "<code>0.99</code>" in response.text
    assert "<code>0.91</code>" in response.text
    assert "<code>0.88</code>" in response.text
    assert '<time datetime="' in response.text and 'title="Exact time:' in response.text
    assert "&lt;needs&gt;" in response.text
    assert "<needs>" not in response.text
    assert "queue=technical" in response.text

    saved = await post_page(
        app,
        "/agent/tickets/HD-DETAIL/notes",
        {"body": "<script>alert(1)</script> internal", "back": "/agent/queues"},
    )
    assert saved.status_code == 303
    with session_scope(factory) as session:
        note = session.scalar(
            select(Message).where(Message.message_type == MessageType.INTERNAL_NOTE)
        )
        assert note is not None
        assert note.author == "development-actor"
        assert note.created_at.tzinfo is not None

    detail = await get_page(app, "/agent/tickets/HD-DETAIL")
    assert "&lt;script&gt;alert(1)&lt;/script&gt; internal" in detail.text
    assert "<script>alert(1)</script>" not in detail.text
    assert "No customer exposure" not in (await get_page(app, "/")).text


@pytest.mark.anyio
async def test_detail_keeps_follow_up_security_review_available(workspace_app):
    app, factory = workspace_app
    add_ticket(
        factory,
        number="HD-SECURITY-FOLLOW-UP",
        subject="Reviewed security case",
        status=TicketStatus.OPEN,
        created_at=datetime.now(timezone.utc),
    )
    with session_scope(factory) as session:
        ticket = session.scalar(
            select(Ticket).where(Ticket.ticket_number == "HD-SECURITY-FOLLOW-UP")
        )
        assert ticket is not None
        ticket.security_review_required = True
        ticket.severity_review_status = "pending"

    CorrectionService(factory).review_severity(
        "HD-SECURITY-FOLLOW-UP",
        urgency="high",
        reason="Security review confirms high severity.",
    )

    response = await get_page(app, "/agent/tickets/HD-SECURITY-FOLLOW-UP")

    assert response.status_code == 200
    assert "Follow-up security review" in response.text
    assert "Record security review" in response.text


@pytest.mark.anyio
async def test_detail_timestamps_are_human_readable_with_exact_machine_values(
    workspace_app,
):
    app, factory = workspace_app
    created_at = datetime(2026, 12, 3, 4, 5, 6, 123456, tzinfo=timezone.utc)
    add_ticket(
        factory,
        number="HD-TIME-DETAIL",
        subject="Timestamp detail",
        status=TicketStatus.OPEN,
        created_at=created_at,
    )

    response = await get_page(app, "/agent/tickets/HD-TIME-DETAIL")

    assert response.status_code == 200
    assert (
        '<time datetime="2026-12-03T04:05:06.123456+00:00" '
        'title="Exact time: 2026-12-03T04:05:06.123456+00:00">'
        "Dec 3, 2026, 04:05 UTC</time>"
    ) in response.text


@pytest.mark.anyio
async def test_long_model_badge_wraps_with_an_accessible_exact_value(workspace_app):
    app, factory = workspace_app
    long_model_version = (
        "urgency-linear-logreg-word-balanced-v1-development-calibration-2026-12-03"
    )
    add_ticket(
        factory,
        number="HD-LONG-MODEL",
        subject="Long model metadata",
        status=TicketStatus.OPEN,
        created_at=datetime.now(timezone.utc),
        model_version=long_model_version,
    )

    response = await get_page(app, "/agent/tickets/HD-LONG-MODEL")

    assert response.status_code == 200
    assert (
        f'<span class="metadata-badge model-badge" '
        f'title="Exact model version: {long_model_version}">'
        f"{long_model_version}</span>"
    ) in response.text


@pytest.mark.anyio
async def test_detail_presentation_labels_private_and_local_reply_boundaries(
    workspace_app,
):
    app, factory = workspace_app
    add_ticket(
        factory,
        number="HD-PRESENTATION-DETAIL",
        subject="Reply boundary",
        status=TicketStatus.OPEN,
        created_at=datetime.now(timezone.utc),
    )
    saved = await post_page(
        app,
        "/agent/tickets/HD-PRESENTATION-DETAIL/notes",
        {"body": "Private review note"},
    )
    assert saved.status_code == 303

    response = await get_page(app, "/agent/tickets/HD-PRESENTATION-DETAIL")

    assert response.status_code == 200
    for expected in (
        'aria-labelledby="conversation-heading"',
        'aria-describedby="note-help"',
        'aria-describedby="reply-help"',
        "Internal workspace note",
        "Replies are recorded in this local workspace only.",
        "Recording a reply does not send email",
        "Generate AI draft",
        "Create manual reply",
    ):
        assert expected in response.text


@pytest.mark.anyio
async def test_invalid_note_is_rejected_without_persistence(workspace_app):
    app, factory = workspace_app
    add_ticket(
        factory,
        number="HD-INVALID-NOTE",
        subject="Note subject",
        status=TicketStatus.OPEN,
        created_at=datetime.now(timezone.utc),
    )

    response = await post_page(
        app, "/agent/tickets/HD-INVALID-NOTE/notes", {"body": "   "}
    )

    assert response.status_code == 422
    assert "note must not be blank" in response.text
    with session_scope(factory) as session:
        assert (
            session.scalar(
                select(Message).where(Message.message_type == MessageType.INTERNAL_NOTE)
            )
            is None
        )
        assert session.scalar(select(Correction)) is None
