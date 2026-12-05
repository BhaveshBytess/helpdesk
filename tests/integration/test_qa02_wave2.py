from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from helpdesk import seed
from helpdesk.classification.service import RawClassification
from helpdesk.corrections import CorrectionService
from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import (
    Category,
    Queue,
    RoutingRule,
    Ticket,
    Urgency,
)
from helpdesk.routing_review import routing_review_context
from helpdesk.sla import SLAConfig
from helpdesk.tickets import TicketCreateInput, TicketCreationService


class FakeClassifier:
    def __init__(self, prediction: RawClassification) -> None:
        self.prediction = prediction

    def predict(self, subject: str, body: str) -> RawClassification:
        return self.prediction


def _prediction(
    *,
    category: str = "technical",
    urgency: str = "normal",
    category_confidence: float = 0.95,
    urgency_confidence: float = 0.95,
) -> RawClassification:
    return RawClassification(
        language="en",
        language_form="english",
        script="latin",
        category=category,
        urgency=urgency,
        language_confidence=0.95,
        category_confidence=category_confidence,
        urgency_confidence=urgency_confidence,
        model_version="qa02-wave2",
    )


def _input(subject: str, body: str) -> TicketCreateInput:
    return TicketCreateInput(
        customer_name="Customer",
        customer_email="customer@example.com",
        subject=subject,
        body=body,
        source="web",
    )


@pytest.fixture
def seed_db(tmp_path: Path):
    engine = create_db_engine(tmp_path / "qa02-seed.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    seed.initialize_queues(factory)
    yield factory
    engine.dispose()


def test_fresh_and_repeat_sample_seed_aligns_priority_and_deadline(seed_db):
    assert seed.load_samples(seed_db) == (600, 0)

    with session_scope(seed_db) as session:
        sample = session.scalar(select(Ticket).where(Ticket.sample_ref == "BL-0049"))
        assert sample is not None
        sample.subject = "Administrator-visible sample edit"
        sample.operational_priority = "normal"
        sample.first_response_deadline = sample.created_at + timedelta(days=1)
        sample_id = sample.id

    assert seed.load_samples(seed_db) == (0, 600)

    with session_scope(seed_db) as session:
        sample = session.get(Ticket, sample_id)
        assert sample is not None
        assert sample.subject == "Administrator-visible sample edit"
        assert sample.urgency is Urgency.URGENT
        assert sample.operational_priority == "urgent"
        assert sample.operational_priority_provisional is False
        assert sample.first_response_deadline == (
            sample.created_at + SLAConfig().response_targets["urgent"]
        )

        samples = session.scalars(
            select(Ticket).where(Ticket.sample_ref.is_not(None))
        ).all()
        assert all(
            ticket.operational_priority == ticket.urgency.value for ticket in samples
        )


def test_sample_seed_does_not_change_customer_ticket(seed_db):
    with session_scope(seed_db) as session:
        triage = session.scalar(select(Queue).where(Queue.slug == "triage"))
        customer_ticket = Ticket(
            ticket_number="HD-CUSTOMER-QA02",
            customer_name="Real customer",
            customer_email="real@example.com",
            subject="Customer-owned ticket",
            source="web",
            queue_id=triage.id,
            urgency=Urgency.HIGH,
            operational_priority="high",
            first_response_deadline=None,
        )
        session.add(customer_ticket)

    assert seed.load_samples(seed_db) == (600, 0)

    with session_scope(seed_db) as session:
        customer_ticket = session.scalar(
            select(Ticket).where(Ticket.ticket_number == "HD-CUSTOMER-QA02")
        )
        assert customer_ticket is not None
        assert customer_ticket.subject == "Customer-owned ticket"
        assert customer_ticket.customer_email == "real@example.com"
        assert customer_ticket.operational_priority == "high"
        assert customer_ticket.first_response_deadline is None


@pytest.fixture
def classification_db(tmp_path: Path):
    engine = create_db_engine(tmp_path / "qa02-classification.sqlite")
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
                name="default security",
                priority=10,
                enabled=True,
                conditions={"category": ["security"]},
                queue_id=queues["security"].id,
            )
        )
        session.add(
            RoutingRule(
                name="default technical",
                priority=20,
                enabled=True,
                conditions={"category": ["technical"]},
                queue_id=queues["technical"].id,
            )
        )
    yield factory
    engine.dispose()


def test_model_only_security_prediction_abstains_until_human_route_confirmation(
    classification_db,
):
    result = TicketCreationService(
        classification_db,
        classifier=FakeClassifier(_prediction(category="security", urgency="urgent")),
    ).create(_input("Password reset", "Please help me reset my password."))

    with session_scope(classification_db) as session:
        ticket = session.get(Ticket, result.ticket_id)
        assert ticket is not None
        assert ticket.queue.slug == "triage"
        assert ticket.category is Category.SECURITY
        assert ticket.initial_decision_reason_code == (
            "model_security_requires_human_route_confirmation"
        )
        assert ticket.automatic_classification_succeeded is False
        assert ticket.security_review_required is False
        assert routing_review_context(ticket)["confirmed"] is False

    reroute = CorrectionService(classification_db).correct(
        result.ticket_number,
        destination_queue="security",
        reason="Agent confirmed the destination after reviewing the model proposal.",
    )
    assert reroute.changed is True

    with session_scope(classification_db) as session:
        ticket = session.get(Ticket, result.ticket_id)
        assert ticket is not None
        assert ticket.queue.slug == "security"
        assert routing_review_context(ticket)["confirmed"] is True


def test_operational_impact_review_has_non_security_reason_code(classification_db):
    result = TicketCreationService(
        classification_db,
        classifier=FakeClassifier(
            _prediction(
                category="technical",
                urgency="urgent",
                category_confidence=0.20,
            )
        ),
    ).create(
        _input(
            "Production API is down",
            "All customers cannot access checkout right now; "
            "this is blocking today's release.",
        )
    )

    with session_scope(classification_db) as session:
        ticket = session.get(Ticket, result.ticket_id)
        assert ticket is not None
        assert ticket.queue.slug == "triage"
        assert ticket.initial_decision_reason_code == (
            "operational_impact_requires_review"
        )
        assert ticket.security_review_required is False
        assert ticket.severity_review_status == "not_required"
