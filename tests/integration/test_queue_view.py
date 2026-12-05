from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import (
    IntakeSource,
    Queue,
    Ticket,
    TicketStatus,
    Urgency,
)
from helpdesk.request_security import _csrf_manager
from helpdesk.security import CSRF_COOKIE_NAME
from helpdesk.tickets.corrections import router as corrections_router
from helpdesk.tickets.queue_view import router
from helpdesk.web import get_session_factory


@pytest.fixture
def queue_app(tmp_path):
    engine = create_db_engine(tmp_path / "queues.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    app = FastAPI()
    app.include_router(router)
    app.include_router(corrections_router)
    app.dependency_overrides[get_session_factory] = lambda: factory
    yield app, factory
    engine.dispose()


async def get_page(app, path="/agent/queues"):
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


def add_queues(
    factory, slugs=("billing", "technical", "security", "account", "other", "triage")
):
    with session_scope(factory) as session:
        session.add_all([Queue(slug=slug, name=slug.title()) for slug in slugs])


def add_ticket(
    factory,
    queue_slug,
    number,
    subject,
    created_at,
    urgency=None,
    *,
    operational_priority=None,
    operational_priority_provisional=False,
    severity_review_status="not_required",
):
    with session_scope(factory) as session:
        queue = session.scalar(select(Queue).where(Queue.slug == queue_slug))
        session.add(
            Ticket(
                ticket_number=number,
                customer_name="Customer",
                customer_email="customer@example.com",
                subject=subject,
                source=IntakeSource.WEB,
                queue_id=queue.id,
                status=TicketStatus.OPEN,
                urgency=urgency,
                operational_priority=operational_priority,
                operational_priority_provisional=operational_priority_provisional,
                severity_review_status=severity_review_status,
                created_at=created_at,
                updated_at=created_at,
            )
        )


@pytest.mark.anyio
async def test_shows_persisted_six_queues_and_actual_counts(queue_app):
    app, factory = queue_app
    add_queues(factory)
    now = datetime.now(timezone.utc)
    add_ticket(factory, "triage", "HD-1", "Needs review", now)
    add_ticket(factory, "billing", "HD-2", "Invoice", now - timedelta(minutes=1))

    response = await get_page(app)

    assert response.status_code == 200
    for name in ("Billing", "Technical", "Security", "Account", "Other", "Triage"):
        assert name in response.text
    assert "Triage" in response.text
    assert "Billing" in response.text
    assert '<span class="queue-count">1' in response.text


@pytest.mark.anyio
async def test_empty_state_and_submitted_ticket_in_triage(queue_app):
    app, factory = queue_app
    response = await get_page(app)
    assert "No queues are configured" in response.text

    add_queues(factory)
    response = await get_page(app)
    assert "No tickets yet." in response.text

    add_ticket(
        factory, "triage", "HD-3", "Submitted request", datetime.now(timezone.utc)
    )
    response = await get_page(app)
    assert "HD-3" in response.text
    assert "Triage" in response.text
    assert "Unclassified" in response.text


@pytest.mark.anyio
async def test_queue_timestamps_are_human_readable_with_exact_machine_value(queue_app):
    app, factory = queue_app
    add_queues(factory)
    created_at = datetime(2026, 12, 3, 4, 5, 6, 123456, tzinfo=timezone.utc)
    add_ticket(factory, "triage", "HD-TIME", "Timestamp subject", created_at)

    response = await get_page(app)

    assert response.status_code == 200
    assert (
        '<time datetime="2026-12-03T04:05:06.123456+00:00" '
        'title="Exact time: 2026-12-03T04:05:06.123456+00:00">'
        "Dec 3, 2026, 04:05 UTC</time>"
    ) in response.text
    assert "2026-12-03 04:05:06.123456" not in response.text


@pytest.mark.anyio
async def test_selected_queue_filters_tickets(queue_app):
    app, factory = queue_app
    add_queues(factory)
    now = datetime.now(timezone.utc)
    add_ticket(factory, "technical", "HD-4", "Technical issue", now)
    add_ticket(factory, "billing", "HD-5", "Billing issue", now)

    response = await get_page(app, "/agent/queues?queue=technical")

    assert "Technical issue" in response.text
    assert "Billing issue" not in response.text


@pytest.mark.anyio
async def test_newest_first_bounded_pagination(queue_app):
    app, factory = queue_app
    add_queues(factory)
    now = datetime.now(timezone.utc)
    for index in range(3):
        add_ticket(
            factory,
            "triage",
            f"HD-{index + 10}",
            f"Subject {index}",
            now - timedelta(days=index),
        )

    response = await get_page(app, "/agent/queues?page=2&page_size=1")

    assert "Subject 1" in response.text
    assert "Subject 0" not in response.text
    assert "Subject 2" not in response.text


@pytest.mark.anyio
async def test_unknown_queue_is_clear_and_subject_is_escaped(queue_app):
    app, factory = queue_app
    add_queues(factory)
    add_ticket(
        factory,
        "triage",
        "HD-20",
        '<script>alert("x")</script>',
        datetime.now(timezone.utc),
        urgency=Urgency.HIGH,
    )

    response = await get_page(app, "/agent/queues?queue=missing")
    assert "Queue “missing” was not found." in response.text
    assert "<script>" not in response.text

    response = await get_page(app)
    assert "&lt;script&gt;" in response.text
    assert "high" in response.text


@pytest.mark.anyio
async def test_pending_severity_review_precedes_ordinary_tickets(queue_app):
    app, factory = queue_app
    add_queues(factory)
    now = datetime.now(timezone.utc)
    add_ticket(
        factory,
        "technical",
        "HD-21",
        "Pending severe review",
        now - timedelta(days=1),
        urgency=Urgency.NORMAL,
        operational_priority="urgent",
        operational_priority_provisional=True,
        severity_review_status="pending",
    )
    add_ticket(
        factory,
        "technical",
        "HD-22",
        "Ordinary request",
        now,
        urgency=Urgency.LOW,
        operational_priority="low",
    )

    response = await get_page(app, "/agent/queues?queue=technical")

    assert response.status_code == 200
    assert response.text.index("HD-21") < response.text.index("HD-22")
    assert "Pending" in response.text
    assert "priority-urgent" in response.text
    assert "Provisional" in response.text

    review = await post_page(
        app,
        "/agent/tickets/HD-21/severity-review",
        {"reason": "Agent confirmed current urgency", "urgency": ""},
    )
    assert review.status_code == 303
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket).where(Ticket.ticket_number == "HD-21"))
        assert ticket.severity_review_status == "confirmed"
        assert ticket.operational_priority == "normal"
        assert ticket.operational_priority_provisional is False

    detail = await get_page(app, "/agent/tickets/HD-21")
    assert "confirmed" in detail.text
    assert "Complete severity review" not in detail.text
