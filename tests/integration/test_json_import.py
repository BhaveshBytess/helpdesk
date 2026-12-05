from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from helpdesk.auth.dependencies import get_auth_session_factory
from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import IntakeSource, Message, Queue, Ticket
from helpdesk.request_security import RequestSecurityMiddleware
from helpdesk.tickets.json_import import (
    get_session_factory,
    router,
)


@pytest.fixture
def db(tmp_path) -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(tmp_path / "json-import.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        session.add(Queue(slug="triage", name="Triage"))
    yield factory
    engine.dispose()


@pytest.fixture
def client(db: sessionmaker[Session]) -> Iterator[TestClient]:
    test_app = FastAPI()
    test_app.include_router(router)
    test_app.add_middleware(RequestSecurityMiddleware)
    test_app.dependency_overrides[get_session_factory] = lambda: db
    test_app.dependency_overrides[get_auth_session_factory] = lambda: db
    with TestClient(test_app) as test_client:
        test_client.get("/csrf-seed")
        test_client.headers["X-CSRF-Token"] = test_client.cookies["csrf_token"]
        yield test_client


def payload() -> dict[str, str]:
    return {
        "from_name": "Meera Sharma",
        "from_email": "meera@example.com",
        "subject": "Support needed",
        "body": "Please help with my account.",
    }


def test_imports_email_and_returns_actual_ticket_number(
    client: TestClient, db: sessionmaker[Session]
) -> None:
    response = client.post("/api/import/email", json=payload())

    assert response.status_code == 201
    ticket_number = response.json()["ticket_number"]
    assert ticket_number.startswith("HD-")
    with session_scope(db) as session:
        ticket = session.scalar(
            select(Ticket).where(Ticket.ticket_number == ticket_number)
        )
        assert ticket is not None
        assert ticket.source is IntakeSource.JSON_IMPORT
        assert ticket.customer_name == "Meera Sharma"
        assert ticket.operational_priority in {"low", "normal", "high", "urgent"}
        assert ticket.severity_review_status in {"not_required", "pending"}
        assert session.scalar(select(Message).where(Message.ticket_id == ticket.id))


def test_import_preserves_utf8_multilingual_content(
    client: TestClient, db: sessionmaker[Session]
) -> None:
    data = payload()
    data.update(
        from_name="মীরা शर्मा",
        subject="सहायता चाहिए",
        body="বাংলা line\nहिंदी line\nEnglish line",
    )

    response = client.post("/api/import/email", json=data)

    assert response.status_code == 201
    with session_scope(db) as session:
        ticket = session.scalar(
            select(Ticket).where(
                Ticket.ticket_number == response.json()["ticket_number"]
            )
        )
        message = session.scalar(select(Message).where(Message.ticket_id == ticket.id))
        assert ticket.customer_name == data["from_name"]
        assert ticket.subject == data["subject"]
        assert message.body == data["body"]


@pytest.mark.parametrize(
    "data",
    [
        {**payload(), "unexpected": "value"},
        {key: value for key, value in payload().items() if key != "body"},
    ],
)
def test_rejects_unknown_or_missing_fields(
    client: TestClient, data: dict[str, str]
) -> None:
    response = client.post("/api/import/email", json=data)

    assert response.status_code == 422
    assert response.json()["detail"]


def test_rejects_malformed_json(client: TestClient) -> None:
    response = client.post(
        "/api/import/email",
        content='{"from_name": "Meera"',
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json()["detail"]


def test_service_failure_returns_safe_error_without_partial_persistence(
    client: TestClient, db: sessionmaker[Session]
) -> None:
    with session_scope(db) as session:
        session.query(Queue).delete()

    response = client.post("/api/import/email", json=payload())

    assert response.status_code == 503
    assert response.json() == {
        "detail": "ticket import is temporarily unavailable",
    }
    assert "triage" not in response.text.lower()
    with session_scope(db) as session:
        assert session.scalar(select(func.count()).select_from(Ticket)) == 0
        assert session.scalar(select(func.count()).select_from(Message)) == 0
