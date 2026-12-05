from datetime import date, datetime, timedelta, timezone

import pytest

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
    Message,
    MessageType,
    Queue,
    Ticket,
    TicketStatus,
    Urgency,
)
from helpdesk.reporting import (
    OperationalReportingService,
    ReportFilters,
    ReportTooLargeError,
    rate_value,
)

UTC = timezone.utc
DAY_ONE = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


@pytest.fixture
def reporting_factory(tmp_path):
    engine = create_db_engine(tmp_path / "reporting.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        billing = Queue(slug="billing", name="Billing")
        technical = Queue(slug="technical", name="Technical")
        triage = Queue(slug="triage", name="Triage")
        session.add_all([billing, technical, triage])
        session.flush()
        tickets = [
            Ticket(
                ticket_number="HD-REPORT-1",
                customer_name="One",
                customer_email="one@example.com",
                subject="First",
                source=IntakeSource.WEB,
                queue_id=billing.id,
                initial_route_queue_id=billing.id,
                status=TicketStatus.OPEN,
                category=Category.BILLING,
                urgency=Urgency.HIGH,
                operational_priority="high",
                automatic_classification_succeeded=True,
                created_at=DAY_ONE,
                first_response_deadline=DAY_ONE + timedelta(hours=4),
            ),
            Ticket(
                ticket_number="HD-REPORT-2",
                customer_name="Two",
                customer_email="two@example.com",
                subject="Second",
                source=IntakeSource.JSON_IMPORT,
                queue_id=technical.id,
                initial_route_queue_id=billing.id,
                status=TicketStatus.PENDING,
                category=Category.TECHNICAL,
                urgency=Urgency.NORMAL,
                operational_priority="normal",
                automatic_classification_succeeded=True,
                created_at=DAY_ONE + timedelta(hours=1),
                first_response_deadline=DAY_ONE + timedelta(hours=2),
            ),
            Ticket(
                ticket_number="HD-REPORT-3",
                customer_name="Three",
                customer_email="three@example.com",
                subject="Third",
                source=IntakeSource.WEB,
                queue_id=triage.id,
                status=TicketStatus.OPEN,
                category=None,
                urgency=None,
                operational_priority="normal",
                created_at=DAY_ONE + timedelta(hours=2),
                first_response_deadline=DAY_ONE + timedelta(hours=2, minutes=30),
            ),
            Ticket(
                ticket_number="HD-REPORT-OUTSIDE",
                customer_name="Outside",
                customer_email="outside@example.com",
                subject="Outside date",
                source=IntakeSource.WEB,
                queue_id=billing.id,
                status=TicketStatus.OPEN,
                category=Category.BILLING,
                urgency=Urgency.LOW,
                operational_priority="low",
                created_at=DAY_ONE + timedelta(days=1),
            ),
        ]
        session.add_all(tickets)
        session.flush()
        session.add_all(
            [
                Message(
                    ticket_id=tickets[0].id,
                    message_type=MessageType.CUSTOMER,
                    author="one@example.com",
                    body="Question",
                    created_at=DAY_ONE + timedelta(minutes=1),
                ),
                Message(
                    ticket_id=tickets[0].id,
                    message_type=MessageType.REPLY,
                    author="agent",
                    body="On time",
                    created_at=DAY_ONE + timedelta(hours=1),
                ),
                Message(
                    ticket_id=tickets[1].id,
                    message_type=MessageType.REPLY,
                    author="agent",
                    body="Late",
                    created_at=DAY_ONE + timedelta(hours=3),
                ),
                Message(
                    ticket_id=tickets[2].id,
                    message_type=MessageType.INTERNAL_NOTE,
                    author="agent",
                    body="Private note must not satisfy SLA",
                    created_at=DAY_ONE + timedelta(hours=2, minutes=1),
                ),
                Correction(
                    ticket_id=tickets[1].id,
                    actor="development-actor",
                    previous_values={"category": "billing"},
                    corrected_values={"category": "technical"},
                    event_type="classification",
                    reason="Reviewed classification",
                    created_at=DAY_ONE + timedelta(hours=4),
                ),
                Correction(
                    ticket_id=tickets[1].id,
                    actor="development-actor",
                    previous_values={"destination_queue": "billing"},
                    corrected_values={"destination_queue": "technical"},
                    event_type="reroute",
                    reason="Reviewed route",
                    created_at=DAY_ONE + timedelta(hours=5),
                ),
            ]
        )
    yield factory
    engine.dispose()


def test_report_uses_one_utc_ticket_scope_and_separates_initial_current_and_gold(
    reporting_factory,
):
    report = OperationalReportingService(reporting_factory).build(
        ReportFilters(start_date=date(2026, 12, 1), end_date=date(2026, 12, 1)),
        now=DAY_ONE + timedelta(hours=5),
    )

    assert report.scope_count == 3
    assert report.routing.initial_route_recorded == 2
    assert report.routing.current_route_comparable == 2
    assert report.routing.current_route_matches_initial == 1
    assert report.routing.current_route_changed == 1
    assert rate_value(report.routing.initial_current_match_rate) == pytest.approx(0.5)
    assert report.evidence.gold_available is False
    assert report.evidence.gold_metrics.startswith("unavailable")


def test_report_uses_actual_review_events_and_authoritative_sla_service(
    reporting_factory,
):
    report = OperationalReportingService(reporting_factory).build(
        ReportFilters(start_date=date(2026, 12, 1), end_date=date(2026, 12, 1)),
        now=DAY_ONE + timedelta(hours=5),
    )

    assert report.corrections.auto_routed_tickets == 2
    assert report.corrections.reviewed_tickets == 1
    assert report.corrections.corrected_tickets == 1
    assert report.corrections.reroute_events == 1
    assert report.corrections.initially_rerouted_tickets == 0
    assert report.corrections.unreviewed_auto_routed_tickets == 1
    assert rate_value(report.corrections.correction_rate_among_reviewed) == 1.0

    assert report.sla.eligible_tickets == 3
    assert report.sla.answered_tickets == 2
    assert report.sla.timely_responses == 1
    assert report.sla.late_responses == 1
    assert report.sla.unanswered_overdue == 1
    assert rate_value(report.sla.response_rate) == pytest.approx(2 / 3)
    assert rate_value(report.sla.timely_response_rate) == 0.5


def test_empty_report_has_zero_counts_and_undefined_rates(reporting_factory):
    report = OperationalReportingService(reporting_factory).build(
        ReportFilters(start_date=date(2030, 1, 1), end_date=date(2030, 1, 2)),
        now=datetime(2030, 1, 2, tzinfo=UTC),
    )

    assert report.scope_count == 0
    assert report.sla.answered_tickets == 0
    assert report.sla.response_rate.denominator == 0
    assert rate_value(report.sla.response_rate) is None
    assert report.corrections.reviewed_tickets == 0


def test_report_fails_closed_when_scope_exceeds_bound(reporting_factory):
    service = OperationalReportingService(reporting_factory, max_tickets=2)

    with pytest.raises(ReportTooLargeError, match="bounded"):
        service.build(
            ReportFilters(start_date=date(2026, 12, 1), end_date=date(2026, 12, 2))
        )


def test_filter_values_are_applied_to_all_report_metrics(reporting_factory):
    report = OperationalReportingService(reporting_factory).build(
        ReportFilters(
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 1),
            queue_slug="technical",
            status="pending",
        ),
        now=DAY_ONE + timedelta(hours=5),
    )

    assert report.scope_count == 1
    assert report.routing.current_route_changed == 1
    assert report.sla.answered_tickets == 1
    assert report.corrections.reviewed_tickets == 1
    assert [(row.label, row.count) for row in report.breakdowns["queue"]] == [
        ("technical", 1)
    ]
