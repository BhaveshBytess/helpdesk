from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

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
    IntakeSource,
    Language,
    LanguageForm,
    Prediction,
    Queue,
    Script,
    Ticket,
    TicketStatus,
    Urgency,
)
from helpdesk.sla_persistence import calculate_ticket_sla, initialize_ticket_sla

UTC = timezone.utc
CREATED = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def factory(tmp_path: Path):
    engine = create_db_engine(tmp_path / "qa02.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        security = Queue(slug="security", name="Security", is_active=True)
        session.add(security)
        session.flush()
        session.add(
            Ticket(
                ticket_number="HD-QA02",
                customer_name="Customer",
                customer_email="customer@example.com",
                subject="Account hacked",
                source=IntakeSource.SAMPLE,
                queue_id=security.id,
                status=TicketStatus.OPEN,
                language=Language.EN,
                language_form=LanguageForm.ENGLISH,
                script=Script.LATIN,
                category=Category.SECURITY,
                urgency=Urgency.URGENT,
                operational_priority="urgent",
                operational_priority_provisional=False,
                severity_review_status="not_required",
                security_escalation=True,
                security_review_required=False,
                initial_route_queue_id=security.id,
                initial_decision_reason_code="confirmed_active_security_incident",
                initial_decision_reason="Initial active security evidence.",
                created_at=CREATED,
                updated_at=CREATED,
            )
        )
        session.flush()
        ticket = session.scalar(select(Ticket))
        assert ticket is not None
        initialize_ticket_sla(ticket)
        session.add(
            Prediction(
                ticket_id=ticket.id,
                language=Language.EN,
                language_form=LanguageForm.ENGLISH,
                script=Script.LATIN,
                category=Category.SECURITY,
                urgency=Urgency.URGENT,
                language_confidence=0.95,
                category_confidence=0.95,
                urgency_confidence=0.833631,
                urgency_scores={"urgent": 0.833631},
                model_version="qa02-fixture",
            )
        )
    yield factory
    engine.dispose()


def test_ordinary_correction_cannot_downgrade_active_security(factory):
    with pytest.raises(CorrectionError, match="security protection"):
        CorrectionService(factory).correct(
            "HD-QA02",
            urgency="normal",
            reason="Routine label correction",
        )

    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket is not None
        assert ticket.urgency is Urgency.URGENT
        assert ticket.operational_priority == "urgent"
        assert ticket.security_escalation is True


def test_explicit_consequential_downgrade_preserves_historical_security_state(
    factory,
):
    result = CorrectionService(factory).review_severity(
        "HD-QA02",
        urgency="normal",
        reason="False alarm confirmed; consequential downgrade approved after review.",
    )
    assert result.changed is True

    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        event = session.scalar(
            select(Correction).where(Correction.event_type == "severity_review")
        )
        audit = session.scalar(
            select(AuditEvent).where(AuditEvent.action == "severity_review_adjudicated")
        )
        assert ticket is not None
        assert event is not None
        assert audit is not None
        assert ticket.urgency is Urgency.NORMAL
        assert ticket.operational_priority == "normal"
        assert ticket.security_escalation is True
        assert ticket.initial_decision_reason_code == (
            "confirmed_active_security_incident"
        )
        assert event.corrected_values["current_security_state"] == (
            "resolved_false_alarm"
        )
        assert event.corrected_values["historical_security_escalation"] is True
        assert audit.details["current_security_state"] == "resolved_false_alarm"


def test_active_security_downgrade_requires_consequential_reason(factory):
    with pytest.raises(CorrectionError, match="consequential downgrade"):
        CorrectionService(factory).review_severity(
            "HD-QA02",
            urgency="normal",
            reason="False alarm reviewed.",
        )

    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket is not None
        assert ticket.operational_priority == "urgent"
        assert ticket.first_response_deadline == CREATED.replace(hour=13)


def test_active_security_review_uses_urgency_when_legacy_priority_is_inconsistent(
    factory,
):
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket is not None
        ticket.operational_priority = "normal"

    with pytest.raises(CorrectionError, match="consequential downgrade"):
        CorrectionService(factory).review_severity(
            "HD-QA02",
            urgency="normal",
            reason="Reviewed.",
        )


def test_reviewed_security_case_allows_later_consequential_downgrade(factory):
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket is not None
        ticket.security_escalation = False
        ticket.security_review_required = True
        ticket.severity_review_status = "pending"
        ticket.urgency = Urgency.HIGH
        ticket.operational_priority = "high"
        ticket.first_response_deadline = CREATED.replace(hour=16)

    first = CorrectionService(factory).review_severity(
        "HD-QA02",
        urgency="high",
        reason="Security review confirms high severity.",
    )
    second = CorrectionService(factory).review_severity(
        "HD-QA02",
        urgency="normal",
        reason="False alarm confirmed; consequential downgrade approved.",
    )

    assert first.changed is True
    assert second.changed is True
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket is not None
        assert ticket.urgency is Urgency.NORMAL
        assert ticket.operational_priority == "normal"
        assert ticket.severity_review_status == "corrected"


def test_escalation_tightens_sla_and_repeated_correction_is_consistent(factory):
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket is not None
        ticket.urgency = Urgency.NORMAL
        ticket.operational_priority = "normal"
        ticket.first_response_deadline = None
        ticket.first_response_at = CREATED + timedelta(minutes=30)
        initialize_ticket_sla(ticket)
        normal_deadline = ticket.first_response_deadline
        assert normal_deadline == CREATED.replace(day=2)

    first = CorrectionService(factory).correct(
        "HD-QA02",
        urgency="urgent",
        reason="Escalated after credible unresolved evidence.",
    )
    second = CorrectionService(factory).correct(
        "HD-QA02",
        urgency="urgent",
        reason="Repeated correction is idempotent.",
    )
    assert first.changed is True
    assert second.changed is False

    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket is not None
        assert ticket.first_response_deadline == CREATED.replace(hour=13)
        assert ticket.first_response_at == CREATED + timedelta(minutes=30)
        result = calculate_ticket_sla(ticket, now=CREATED.replace(hour=14))
        assert result.first_reply_at == CREATED + timedelta(minutes=30)
        assert result.response_met is True


def test_high_to_urgent_correction_tightens_existing_sla(factory):
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket is not None
        ticket.urgency = Urgency.HIGH
        ticket.operational_priority = "high"
        ticket.first_response_deadline = CREATED.replace(hour=16)

    CorrectionService(factory).correct(
        "HD-QA02",
        urgency="urgent",
        reason="Escalated after a high-priority review.",
    )

    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket is not None
        assert ticket.first_response_deadline == CREATED.replace(hour=13)


def test_unresolved_security_review_keeps_high_protection(factory):
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket is not None
        ticket.security_escalation = False
        ticket.security_review_required = True
        ticket.severity_review_status = "pending"
        ticket.urgency = Urgency.URGENT
        ticket.operational_priority = "high"
        ticket.first_response_deadline = CREATED.replace(hour=16)

    CorrectionService(factory).correct(
        "HD-QA02",
        urgency="high",
        reason="Corrected raw urgency while retaining security review.",
    )

    with pytest.raises(CorrectionError, match="security protection"):
        CorrectionService(factory).correct(
            "HD-QA02",
            urgency="normal",
            reason="Routine label correction",
        )

    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        prediction = session.scalar(select(Prediction))
        assert ticket is not None
        assert prediction is not None
        assert ticket.operational_priority == "high"
        assert ticket.severity_review_status == "pending"
        assert ticket.first_response_deadline == CREATED.replace(hour=16)
        assert prediction.urgency is Urgency.URGENT
        assert prediction.urgency_scores == {"urgent": 0.833631}
