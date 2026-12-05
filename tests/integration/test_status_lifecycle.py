from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import IntakeSource, Queue, Ticket, TicketStatus, TicketStatusEvent
from helpdesk.request_security import _csrf_manager
from helpdesk.security import CSRF_COOKIE_NAME
from helpdesk.status import (
    DEVELOPMENT_ACTOR,
    StatusTransitionError,
    change_ticket_status,
)
from helpdesk.tickets.status import router
from helpdesk.web import get_session_factory


@pytest.fixture
def factory(tmp_path: Path):
    engine = create_db_engine(tmp_path / "status.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        queue = Queue(slug="triage", name="Triage")
        session.add(queue)
        session.flush()
        session.add(
            Ticket(
                ticket_number="HD-STATUS",
                customer_name="Customer",
                customer_email="customer@example.com",
                subject="Status subject",
                source=IntakeSource.WEB,
                queue_id=queue.id,
                status=TicketStatus.OPEN,
            )
        )
    yield factory
    engine.dispose()


def test_status_change_updates_ticket_and_appends_audit_event(factory):
    result = change_ticket_status(
        factory,
        "HD-STATUS",
        TicketStatus.PENDING,
        reason="Waiting for customer",
    )

    assert result.transition.previous is TicketStatus.OPEN
    assert result.transition.current is TicketStatus.PENDING
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        event = session.scalar(select(TicketStatusEvent))
        assert ticket.status is TicketStatus.PENDING
        assert event is not None
        assert event.previous_status is TicketStatus.OPEN
        assert event.new_status is TicketStatus.PENDING
        assert event.actor == DEVELOPMENT_ACTOR


def test_closed_ticket_requires_explicit_reopen(factory):
    with session_scope(factory) as session:
        session.scalar(select(Ticket)).status = TicketStatus.CLOSED

    with pytest.raises(StatusTransitionError, match="explicit"):
        change_ticket_status(factory, "HD-STATUS", "open", reason="Customer replied")

    change_ticket_status(
        factory,
        "HD-STATUS",
        "open",
        reason="Customer replied",
        reopen=True,
    )
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket.status is TicketStatus.OPEN


def test_invalid_transition_leaves_ticket_and_history_unchanged(factory):
    with pytest.raises(StatusTransitionError, match="not approved"):
        change_ticket_status(factory, "HD-STATUS", "closed", reason="Skip workflow")

    with session_scope(factory) as session:
        assert session.scalar(select(Ticket)).status is TicketStatus.OPEN
        assert session.scalar(select(TicketStatusEvent)) is None


def test_status_event_failure_rolls_back_ticket_update(factory, monkeypatch):
    from sqlalchemy.orm import Session

    original_add = Session.add

    def fail_event(self, instance, _warn=True):
        if isinstance(instance, TicketStatusEvent):
            raise RuntimeError("status event unavailable")
        return original_add(self, instance, _warn=_warn)

    monkeypatch.setattr(Session, "add", fail_event)
    with pytest.raises(RuntimeError, match="status event unavailable"):
        change_ticket_status(factory, "HD-STATUS", "pending", reason="Atomic test")

    with session_scope(factory) as session:
        assert session.scalar(select(Ticket)).status is TicketStatus.OPEN
        assert session.scalar(select(TicketStatusEvent)) is None


@pytest.mark.anyio
async def test_status_endpoint_persists_transition_and_audit_event(factory):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session_factory] = lambda: factory
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            token = _csrf_manager().issue()
            client.cookies.set(CSRF_COOKIE_NAME, token)
            response = await client.post(
                "/agent/tickets/HD-STATUS/status",
                data={
                    "status": "pending",
                    "reason": "Waiting for customer",
                    "csrf_token": token,
                },
                follow_redirects=False,
            )

        assert response.status_code == 303
        with session_scope(factory) as session:
            ticket = session.scalar(select(Ticket))
            event = session.scalar(select(TicketStatusEvent))
            assert ticket.status is TicketStatus.PENDING
            assert event.reason == "Waiting for customer"
    finally:
        app.dependency_overrides.clear()
