import re
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from helpdesk.classification.incident_policy import decide_incident_policy
from helpdesk.classification.service import RawClassification
from helpdesk.corrections import CorrectionError, CorrectionService
from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import (
    AuditEvent,
    Category,
    Correction,
    Queue,
    RoutingRule,
    Ticket,
)
from helpdesk.request_security import RequestSecurityMiddleware
from helpdesk.routing_review import routing_review_context
from helpdesk.sla import SLAConfig
from helpdesk.tickets import TicketCreateInput, TicketCreationService
from helpdesk.tickets.corrections import router as corrections_router
from helpdesk.tickets.json_import import router as import_router
from helpdesk.tickets.public import router as public_router
from helpdesk.web import get_session_factory


class FakeClassifier:
    def __init__(self, *, category: str = "billing", urgency: str = "normal"):
        self.prediction = RawClassification(
            language="en",
            language_form="english",
            script="latin",
            category=category,
            urgency=urgency,
            language_confidence=0.95,
            category_confidence=0.95,
            urgency_confidence=0.95,
            model_version="release-test-statistical",
        )

    def predict(self, subject: str, body: str) -> RawClassification:
        return self.prediction


@pytest.mark.parametrize(
    ("subject", "body", "action", "reason_code"),
    [
        (
            "Account hacked",
            "Someone took over my account and is still logging in.",
            "security_escalation",
            "confirmed_active_security_incident",
        ),
        (
            "Ransomware",
            "Ransomware encrypted all files and they are inaccessible now.",
            "security_escalation",
            "confirmed_active_security_incident",
        ),
        (
            "Uncertain security",
            "A suspicious email asked for my password; I am not sure.",
            "security_review",
            "suspected_security_incident",
        ),
        (
            "Resolved historical",
            "Last year my account was hacked but it was fixed and closed.",
            "ordinary",
            "non_active_security_context",
        ),
        (
            "Invoice question",
            "Please explain my invoice total.",
            "ordinary",
            "ordinary_account_case",
        ),
    ],
)
def test_release_security_policy_cases_are_conservative(
    subject, body, action, reason_code
):
    decision = decide_incident_policy(
        subject,
        body,
        security_queue_id=2,
        triage_queue_id=1,
    )
    assert decision.action == action
    assert decision.reason_code == reason_code


def _input(source: str = "web", subject: str = "Invoice question") -> TicketCreateInput:
    return TicketCreateInput(
        customer_name="Customer",
        customer_email="customer@example.com",
        subject=subject,
        body="Please help.",
        source=source,
    )


@pytest.fixture
def factory(tmp_path: Path) -> sessionmaker[Session]:
    engine = create_db_engine(tmp_path / "release-routing.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        queues = {
            slug: Queue(slug=slug, name=slug.title(), is_active=True)
            for slug in ("triage", "billing", "technical", "security", "account")
        }
        session.add_all(queues.values())
        session.flush()
        session.add(
            RoutingRule(
                name="billing rule",
                priority=10,
                enabled=True,
                conditions={"category": ["billing"]},
                queue_id=queues["billing"].id,
            )
        )
    yield factory
    engine.dispose()


def test_new_statistical_route_is_provisional_until_explicit_confirmation(factory):
    result = TicketCreationService(
        factory, classifier=FakeClassifier(category="billing")
    ).create(_input())

    with session_scope(factory) as session:
        ticket = session.get(Ticket, result.ticket_id)
        assert ticket is not None
        assert ticket.queue.slug == "billing"
        state = routing_review_context(ticket)
        assert state["status"] == "pending"
        assert state["provisional"] is True
        assert state["confirmed"] is False
        assert state["deadline"] == ticket.created_at + SLAConfig().severe_review_target
        assert session.scalar(select(Correction)) is None


def test_confirmation_is_append_only_audited_and_preserves_prediction(factory):
    result = TicketCreationService(
        factory, classifier=FakeClassifier(category="billing")
    ).create(_input())

    confirmed = CorrectionService(factory).confirm_routing(
        result.ticket_number, reason="Agent verified billing owns this request"
    )

    assert confirmed.changed is True
    assert confirmed.event_type == "routing_review"
    with session_scope(factory) as session:
        ticket = session.get(Ticket, result.ticket_id)
        assert ticket is not None
        assert routing_review_context(ticket)["confirmed"] is True
        prediction = ticket.predictions[0]
        assert prediction.category is Category.BILLING
        event = session.scalar(select(Correction))
        assert event.event_type == "routing_review"
        audit = session.scalar(
            select(AuditEvent).where(AuditEvent.action == "routing_review_confirmed")
        )
        assert audit is not None
        assert audit.entity_id == result.ticket_number

    assert CorrectionService(factory).confirm_routing(
        result.ticket_number, reason="Duplicate confirmation"
    ) == confirmed.__class__(changed=False)


def test_reroute_is_a_human_route_decision_and_correction_is_not(factory):
    result = TicketCreationService(
        factory, classifier=FakeClassifier(category="billing")
    ).create(_input())
    service = CorrectionService(factory)

    service.correct(
        result.ticket_number, category="technical", reason="Label needs correction"
    )
    with session_scope(factory) as session:
        ticket = session.get(Ticket, result.ticket_id)
        assert ticket is not None
        assert routing_review_context(ticket)["confirmed"] is False

    service.correct(
        result.ticket_number,
        destination_queue="technical",
        reason="Technical team owns the corrected request",
    )
    with session_scope(factory) as session:
        ticket = session.get(Ticket, result.ticket_id)
        assert ticket is not None
        assert ticket.queue.slug == "technical"
        assert routing_review_context(ticket)["confirmed"] is True


def test_routing_review_deadline_is_bounded_and_exact_deadline_is_not_overdue(
    factory,
):
    result = TicketCreationService(
        factory, classifier=FakeClassifier(category="billing")
    ).create(_input())
    with session_scope(factory) as session:
        ticket = session.get(Ticket, result.ticket_id)
        assert ticket is not None
        deadline = ticket.created_at + timedelta(minutes=15)
        assert routing_review_context(ticket, now=deadline)["overdue"] is False
        assert (
            routing_review_context(ticket, now=deadline + timedelta(microseconds=1))[
                "overdue"
            ]
            is True
        )


def test_untrusted_actor_cannot_confirm_or_mutate_route(factory):
    result = TicketCreationService(
        factory, classifier=FakeClassifier(category="billing")
    ).create(_input())

    with pytest.raises(CorrectionError, match="not trusted"):
        CorrectionService(factory).confirm_routing(
            result.ticket_number,
            reason="spoofed",
            actor="client-input",
        )
    with session_scope(factory) as session:
        ticket = session.get(Ticket, result.ticket_id)
        assert ticket is not None
        assert routing_review_context(ticket)["confirmed"] is False
        assert session.scalar(select(Correction)) is None


@pytest.mark.anyio
async def test_browser_and_json_intake_keep_release_review_pending(
    factory, monkeypatch
):
    monkeypatch.setattr("helpdesk.tickets.public.get_session_factory", lambda: factory)
    app = FastAPI()
    app.include_router(public_router)
    app.include_router(import_router)
    app.include_router(corrections_router)
    app.add_middleware(RequestSecurityMiddleware)
    app.dependency_overrides[get_session_factory] = lambda: factory

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        form = await client.get("/")
        assert form.status_code == 200
        token_match = re.search(r'name="csrf_token" value="([^"]+)"', form.text)
        assert token_match is not None
        token = token_match.group(1)
        assert client.cookies["csrf_token"] == token
        browser = await client.post(
            "/tickets",
            data={
                "csrf_token": token,
                "name": "Browser Customer",
                "email": "browser@example.com",
                "subject": "Billing help",
                "body": "Please explain this invoice.",
            },
            follow_redirects=False,
        )
        assert browser.status_code == 303
        location = browser.headers["location"]
        browser_ticket_number = location.split("ticket_number=", 1)[1]
        confirmation = await client.post(
            f"/agent/tickets/{browser_ticket_number}/routing-review",
            data={
                "csrf_token": token,
                "reason": "Agent verified the billing destination",
            },
            follow_redirects=False,
        )
        assert confirmation.status_code == 303

        imported = await client.post(
            "/api/import/email",
            json={
                "from_name": "Import Customer",
                "from_email": "import@example.com",
                "subject": "Billing import",
                "body": "Please explain this invoice.",
            },
            headers={"X-CSRF-Token": token},
        )
        assert imported.status_code == 201

    with session_scope(factory) as session:
        tickets = session.scalars(select(Ticket).order_by(Ticket.id)).all()
        assert len(tickets) == 2
        assert routing_review_context(tickets[0])["confirmed"] is True
        assert routing_review_context(tickets[1])["confirmed"] is False
