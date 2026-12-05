from fastapi.testclient import TestClient

from helpdesk.app import app
from helpdesk.db import create_db_engine, create_schema, create_session_factory


def test_health_endpoint() -> None:
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_checks_database(tmp_path, monkeypatch) -> None:
    engine = create_db_engine(tmp_path / "ready.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    monkeypatch.setattr("helpdesk.app.get_session_factory", lambda: factory)
    try:
        response = TestClient(app).get("/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ready", "database": "ok"}
    finally:
        engine.dispose()


def test_readiness_fails_when_schema_is_missing(tmp_path, monkeypatch) -> None:
    engine = create_db_engine(tmp_path / "not-ready.sqlite")
    factory = create_session_factory(engine)
    monkeypatch.setattr("helpdesk.app.get_session_factory", lambda: factory)
    try:
        response = TestClient(app).get("/ready")
        assert response.status_code == 503
        assert response.json() == {"detail": "application database is not ready"}
    finally:
        engine.dispose()
