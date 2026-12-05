from pathlib import Path

import pytest
from sqlalchemy import select

from helpdesk import corrections
from helpdesk.corrections import (
    DEVELOPMENT_ACTOR,
    CorrectionService,
    correction_report,
)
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
    Prediction,
    Queue,
    Script,
    Ticket,
    Urgency,
)


@pytest.fixture
def factory(tmp_path: Path):
    engine = create_db_engine(tmp_path / "corrections.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        session.add_all(
            [
                Queue(slug="triage", name="Triage", is_active=True),
                Queue(slug="billing", name="Billing", is_active=True),
                Queue(slug="closed", name="Closed", is_active=False),
            ]
        )
        session.flush()
        triage = session.scalar(select(Queue).where(Queue.slug == "triage"))
        session.add(
            Ticket(
                ticket_number="HD-CORRECTION",
                customer_name="Customer",
                customer_email="customer@example.com",
                subject="Invoice",
                source=IntakeSource.SAMPLE,
                queue_id=triage.id,
                language=Language.EN,
                language_form=LanguageForm.ENGLISH,
                script=Script.LATIN,
                category=Category.OTHER,
                urgency=Urgency.NORMAL,
                initial_route_queue_id=triage.id,
                initial_decision_reason_code="matched_rule",
                initial_decision_reason="Initial automated route",
                automatic_classification_succeeded=True,
            )
        )
        session.flush()
        session.add(
            Prediction(
                ticket_id=session.scalar(select(Ticket)).id,
                language=Language.EN,
                language_form=LanguageForm.ENGLISH,
                script=Script.LATIN,
                category=Category.OTHER,
                urgency=Urgency.NORMAL,
                language_confidence=0.9,
                category_confidence=0.8,
                urgency_confidence=0.7,
                model_version="test-model",
            )
        )
    yield factory
    engine.dispose()


def test_classification_correction_is_consistent_and_append_only(factory):
    service = CorrectionService(factory)
    result = service.correct(
        "HD-CORRECTION",
        language="hi",
        category="billing",
        urgency="high",
        reason="Agent review found the correct labels",
    )
    assert result.changed is True

    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        events = session.scalars(select(Correction).order_by(Correction.id)).all()
        assert ticket.language is Language.HI
        assert ticket.language_form is LanguageForm.HINGLISH
        assert ticket.script is Script.LATIN
        assert ticket.category is Category.BILLING
        assert ticket.urgency is Urgency.HIGH
        assert ticket.initial_route_queue_id is not None
        assert ticket.initial_decision_reason_code == "matched_rule"
        assert ticket.automatic_classification_succeeded is True
        prediction = session.scalar(select(Prediction))
        assert prediction.category is Category.OTHER
        assert prediction.category_confidence == 0.8
        assert len(events) == 1
        assert events[0].actor == DEVELOPMENT_ACTOR
        assert events[0].event_type == "classification"


def test_prediction_orm_update_and_delete_are_rejected(factory):
    with factory() as session:
        prediction = session.scalar(select(Prediction))
        prediction.category = Category.BILLING
        with pytest.raises(ValueError, match="append-only"):
            session.commit()
        session.rollback()

    with factory() as session:
        prediction = session.scalar(select(Prediction))
        session.delete(prediction)
        with pytest.raises(ValueError, match="append-only"):
            session.commit()
        session.rollback()

    with session_scope(factory) as session:
        prediction = session.scalar(select(Prediction))
        assert prediction.category is Category.OTHER


def test_mixed_script_language_correction_derives_native_language_form(factory):
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        ticket.script = Script.MIXED

    result = CorrectionService(factory).correct(
        "HD-CORRECTION", language="hi", reason="Mixed native script is present"
    )

    assert result.changed is True
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket.language is Language.HI
        assert ticket.language_form is LanguageForm.HINDI
        assert ticket.script is Script.MIXED


def test_reroute_is_distinct_and_rejects_inactive_queue(factory):
    service = CorrectionService(factory)
    result = service.correct(
        "HD-CORRECTION", destination_queue="billing", reason="Manual assignment"
    )
    assert result.event_type == "reroute"
    with pytest.raises(corrections.QueueNotFoundError):
        service.correct(
            "HD-CORRECTION", destination_queue="closed", reason="Should fail"
        )

    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket.queue.slug == "billing"
        assert ticket.initial_route_queue_id != ticket.queue_id
        assert session.scalar(
            select(Correction).where(Correction.event_type == "reroute")
        )


def test_noop_and_untrusted_actor_do_not_append(factory):
    service = CorrectionService(factory)
    assert service.correct(
        "HD-CORRECTION", reason="No change"
    ) == corrections.CorrectionResult(False)
    with pytest.raises(corrections.CorrectionError):
        service.correct(
            "HD-CORRECTION", category="billing", reason="No", actor="client-input"
        )
    with session_scope(factory) as session:
        assert session.scalar(select(Correction)) is None


def test_failed_transaction_rolls_back_ticket_update_and_event(factory, monkeypatch):
    def fail_constructor(*args, **kwargs):
        raise RuntimeError("event insert failed")

    monkeypatch.setattr(corrections, "Correction", fail_constructor)
    with pytest.raises(RuntimeError, match="event insert failed"):
        CorrectionService(factory).correct(
            "HD-CORRECTION", category="billing", reason="Agent review"
        )

    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        assert ticket.category is Category.OTHER
        assert session.scalar(select(Correction)) is None


def test_correction_report_has_explicit_review_denominators(factory):
    report = correction_report(factory)
    assert report.auto_routed_tickets == 1
    assert report.reviewed_tickets == 0
    assert report.unreviewed_auto_routed_tickets == 1
    assert report.corrected_tickets == 0
    assert report.classification_correction_rate_among_reviewed == 0.0
    assert report.confirmed_correct_tickets == 0

    service = CorrectionService(factory)
    service.correct("HD-CORRECTION", category="billing", reason="Reviewed label")
    service.correct(
        "HD-CORRECTION", destination_queue="billing", reason="Reviewed route"
    )
    report = correction_report(factory)
    assert report.reviewed_tickets == 1
    assert report.reviewed_auto_routed_tickets == 1
    assert report.classification_correction_events == 1
    assert report.reroute_events == 1
    assert report.corrected_tickets == 1
    assert report.initially_rerouted_tickets == 0
    assert report.classification_correction_rate_among_reviewed == 1.0
    assert report.unreviewed_auto_routed_tickets == 0


def test_severity_confirmation_preserves_prediction_and_records_review(factory):
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        ticket.severity_review_status = "pending"
        ticket.operational_priority = "urgent"
        ticket.operational_priority_provisional = True

    result = CorrectionService(factory).review_severity(
        "HD-CORRECTION",
        reason="Agent confirmed the original urgency",
    )

    assert result.changed is True
    assert result.event_type == "severity_review"
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        prediction = session.scalar(select(Prediction))
        event = session.scalar(
            select(Correction).where(Correction.event_type == "severity_review")
        )
        assert ticket.urgency is Urgency.NORMAL
        assert ticket.operational_priority == "normal"
        assert ticket.operational_priority_provisional is False
        assert ticket.severity_review_status == "confirmed"
        assert prediction.urgency is Urgency.NORMAL
        assert event is not None
        assert event.previous_values["operational_priority"] == "urgent"
    assert correction_report(factory).confirmed_correct_tickets == 1


def test_severity_correction_marks_review_corrected_and_preserves_prediction(factory):
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        ticket.severity_review_status = "pending"
        ticket.operational_priority = "urgent"
        ticket.operational_priority_provisional = True

    result = CorrectionService(factory).review_severity(
        "HD-CORRECTION",
        urgency="high",
        reason="Agent corrected the urgency after review",
    )

    assert result.changed is True
    with session_scope(factory) as session:
        ticket = session.scalar(select(Ticket))
        prediction = session.scalar(select(Prediction))
        assert ticket.urgency is Urgency.HIGH
        assert ticket.operational_priority == "high"
        assert ticket.operational_priority_provisional is False
        assert ticket.severity_review_status == "corrected"
        assert prediction.urgency is Urgency.NORMAL
