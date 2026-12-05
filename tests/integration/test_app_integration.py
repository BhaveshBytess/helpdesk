from collections.abc import Iterator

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
from helpdesk.models import Queue, Ticket
from helpdesk.web import get_session_factory
from tests.integration.auth_helpers import login_as_admin


@pytest.fixture
def application(tmp_path, monkeypatch) -> Iterator[tuple[TestClient, object]]:
    engine = create_db_engine(tmp_path / "application.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        session.add_all(
            [
                Queue(slug=slug, name=slug.title())
                for slug in (
                    "billing",
                    "technical",
                    "security",
                    "account",
                    "other",
                    "triage",
                )
            ]
        )
    monkeypatch.setattr("helpdesk.web._session_factory", factory)
    app.dependency_overrides[get_session_factory] = lambda: factory
    with TestClient(app) as client:
        login_as_admin(client, factory)
        yield client, factory
    app.dependency_overrides.clear()
    engine.dispose()


def test_registered_routes_share_health_intake_import_and_queue_view(
    application,
) -> None:
    client, factory = application

    assert client.get("/health").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/agent/queues").status_code == 200
    assert client.get("/agent/reports").status_code == 200

    response = client.post(
        "/tickets",
        data={
            "name": "Customer",
            "email": "customer@example.com",
            "subject": "Need help",
            "body": "Please help.",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    ticket_number = response.headers["location"].split("=", 1)[1]

    assert ticket_number in client.get(response.headers["location"]).text
    with session_scope(factory) as session:
        ticket = session.scalar(
            select(Ticket).where(Ticket.ticket_number == ticket_number)
        )
        assert ticket is not None
        assert ticket.queue.slug == "triage"
