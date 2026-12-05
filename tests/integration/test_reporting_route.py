from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import Category, IntakeSource, Queue, Ticket, TicketStatus, Urgency
from helpdesk.tickets.reporting import router
from helpdesk.web import get_session_factory

UTC = timezone.utc


def test_report_route_renders_filtered_server_report(tmp_path):
    engine = create_db_engine(tmp_path / "report-route.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        queue = Queue(slug="triage", name="Triage")
        session.add(queue)
        session.flush()
        session.add(
            Ticket(
                ticket_number="HD-REPORT-ROUTE",
                customer_name="Customer",
                customer_email="customer@example.com",
                subject="Operational report",
                source=IntakeSource.WEB,
                queue_id=queue.id,
                status=TicketStatus.OPEN,
                category=Category.TECHNICAL,
                urgency=Urgency.NORMAL,
                created_at=datetime(2026, 12, 1, 12, tzinfo=UTC),
            )
        )

    application = FastAPI()
    application.include_router(router)
    application.dependency_overrides[get_session_factory] = lambda: factory
    try:
        with TestClient(application) as client:
            response = client.get(
                "/agent/reports",
                params={
                    "start_date": "2026-12-01",
                    "end_date": "2026-12-01",
                    "urgency": "normal",
                    "category": "technical",
                    "source": "web",
                },
            )
            assert response.status_code == 200
            assert "Operational report" in response.text
            assert "HD-REPORT-ROUTE" not in response.text
            assert "1 persisted ticket" in response.text
            assert 'name="urgency"' in response.text
            assert 'name="category"' in response.text
            assert 'name="source"' in response.text
    finally:
        application.dependency_overrides.clear()
        engine.dispose()


def test_report_route_rejects_invalid_utc_date(tmp_path):
    engine = create_db_engine(tmp_path / "invalid-report-route.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    application = FastAPI()
    application.include_router(router)
    application.dependency_overrides[get_session_factory] = lambda: factory
    try:
        with TestClient(application) as client:
            response = client.get("/agent/reports?start_date=not-a-date")
            assert response.status_code == 422
            assert "YYYY-MM-DD" in response.text
    finally:
        application.dependency_overrides.clear()
        engine.dispose()
