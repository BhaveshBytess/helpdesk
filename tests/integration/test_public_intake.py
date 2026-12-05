import re
from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import Message, Queue, Ticket
from helpdesk.tickets.public import router
from tests.integration.auth_helpers import csrf_header


def make_client(tmp_path):
    engine = create_db_engine(tmp_path / "public.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        session.add(Queue(slug="triage", name="Triage"))

    app = FastAPI()
    app.include_router(router)
    app.state.session_factory = factory
    return TestClient(app), factory, engine


def submission_token(client):
    response = client.get("/")
    match = re.search(r'name="submission_token" value="([^"]+)"', response.text)
    assert match is not None
    return match.group(1)


def test_form_has_labeled_utf8_fields(tmp_path):
    client, _, engine = make_client(tmp_path)
    try:
        response = client.get("/")
        assert response.status_code == 200
        assert '<meta charset="utf-8">' in response.text
        for field in ("name", "email", "subject", "body"):
            assert f'for="{field}"' in response.text
            assert f'name="{field}"' in response.text
    finally:
        engine.dispose()


def test_replayed_submission_token_returns_original_receipt_without_duplicates(
    tmp_path, monkeypatch
):
    client, factory, engine = make_client(tmp_path)
    monkeypatch.setattr("helpdesk.tickets.public.get_session_factory", lambda: factory)
    try:
        csrf_header(client)
        token = submission_token(client)
        data = {
            "name": "Asha Example",
            "email": "asha@example.com",
            "subject": "Login support",
            "body": "I cannot sign in.",
            "submission_token": token,
        }
        first = client.post("/tickets", data=data, follow_redirects=False)
        second = client.post("/tickets", data=data, follow_redirects=False)

        assert first.status_code == 303
        assert second.status_code == 303
        assert second.headers["location"] == first.headers["location"]
        with session_scope(factory) as session:
            assert session.scalar(select(func.count()).select_from(Ticket)) == 1
            assert session.scalar(select(func.count()).select_from(Message)) == 1
    finally:
        engine.dispose()


def test_new_form_token_allows_intentional_identical_submission(tmp_path, monkeypatch):
    client, factory, engine = make_client(tmp_path)
    monkeypatch.setattr("helpdesk.tickets.public.get_session_factory", lambda: factory)
    try:
        csrf_header(client)
        data = {
            "name": "Asha Example",
            "email": "asha@example.com",
            "subject": "Login support",
            "body": "I cannot sign in.",
        }
        first_data = {**data, "submission_token": submission_token(client)}
        first = client.post("/tickets", data=first_data, follow_redirects=False)
        second_data = {**data, "submission_token": submission_token(client)}
        second = client.post("/tickets", data=second_data, follow_redirects=False)

        assert first.status_code == 303
        assert second.status_code == 303
        assert second.headers["location"] != first.headers["location"]
        with session_scope(factory) as session:
            assert session.scalar(select(func.count()).select_from(Ticket)) == 2
            assert session.scalar(select(func.count()).select_from(Message)) == 2
    finally:
        engine.dispose()


def test_concurrent_replay_creates_one_ticket_and_returns_one_receipt(
    tmp_path, monkeypatch
):
    client, factory, engine = make_client(tmp_path)
    monkeypatch.setattr("helpdesk.tickets.public.get_session_factory", lambda: factory)
    try:
        csrf_header(client)
        data = {
            "name": "Asha Example",
            "email": "asha@example.com",
            "subject": "Login support",
            "body": "I cannot sign in.",
            "submission_token": submission_token(client),
        }

        def submit(_):
            return client.post("/tickets", data=data, follow_redirects=False)

        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(submit, range(2)))

        assert [response.status_code for response in responses] == [303, 303]
        assert len({response.headers["location"] for response in responses}) == 1
        with session_scope(factory) as session:
            assert session.scalar(select(func.count()).select_from(Ticket)) == 1
            assert session.scalar(select(func.count()).select_from(Message)) == 1
    finally:
        engine.dispose()


def test_arbitrary_ticket_number_does_not_render_success_receipt(tmp_path, monkeypatch):
    client, factory, engine = make_client(tmp_path)
    monkeypatch.setattr("helpdesk.tickets.public.get_session_factory", lambda: factory)
    try:
        csrf_header(client)
        client.post(
            "/tickets",
            data={
                "name": "Asha Example",
                "email": "asha@example.com",
                "subject": "Login support",
                "body": "I cannot sign in.",
                "submission_token": submission_token(client),
            },
            follow_redirects=False,
        )
        response = client.get("/?ticket_number=HD-NOT-A-TICKET")
        assert response.status_code == 200
        assert "Request received" not in response.text
        assert "Your support request was submitted." not in response.text
    finally:
        engine.dispose()


def test_receipt_cookie_honors_secure_cookie_configuration(tmp_path, monkeypatch):
    client, factory, engine = make_client(tmp_path)
    monkeypatch.setattr("helpdesk.tickets.public.get_session_factory", lambda: factory)
    try:
        monkeypatch.setenv("HELPDESK_COOKIE_SECURE", "true")
        csrf_header(client)
        response = client.post(
            "/tickets",
            data={
                "name": "Asha Example",
                "email": "asha@example.com",
                "subject": "Login support",
                "body": "I cannot sign in.",
                "submission_token": submission_token(client),
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        receipt_cookie = next(
            value
            for value in response.headers.get_list("set-cookie")
            if value.startswith("helpdesk_receipt=")
        )
        assert "Secure" in receipt_cookie
    finally:
        engine.dispose()


def test_forged_submission_token_is_rejected_without_persistence(tmp_path, monkeypatch):
    client, factory, engine = make_client(tmp_path)
    monkeypatch.setattr("helpdesk.tickets.public.get_session_factory", lambda: factory)
    try:
        csrf_header(client)
        response = client.post(
            "/tickets",
            data={
                "name": "Asha Example",
                "email": "asha@example.com",
                "subject": "Login support",
                "body": "I cannot sign in.",
                "submission_token": "forged-token",
            },
        )
        assert response.status_code == 400
        with session_scope(factory) as session:
            assert session.scalar(select(func.count()).select_from(Ticket)) == 0
            assert session.scalar(select(func.count()).select_from(Message)) == 0
    finally:
        engine.dispose()


def test_valid_multilingual_submission_redirects_with_persisted_number(
    tmp_path, monkeypatch
):
    client, factory, engine = make_client(tmp_path)
    monkeypatch.setattr("helpdesk.tickets.public.get_session_factory", lambda: factory)
    try:
        csrf_header(client)
        response = client.post(
            "/tickets",
            data={
                "name": "মীরা शर्मा",
                "email": "meera@example.com",
                "subject": "सहायता চাই",
                "body": "বাংলা বার্তা\nहिंदी संदेश\nEnglish message",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        location = response.headers["location"]
        assert "ticket_number=HD-" in location

        confirmation = client.get(location)
        assert confirmation.status_code == 200
        assert "Your support request was submitted." in confirmation.text
        assert location.split("=", 1)[1] in confirmation.text
        with session_scope(factory) as session:
            ticket = session.scalar(select(Ticket))
            message = session.scalar(select(Message))
            assert ticket.customer_name == "মীরা शर्मा"
            assert ticket.operational_priority in {"low", "normal", "high", "urgent"}
            assert ticket.severity_review_status in {"not_required", "pending"}
            assert message.body == "বাংলা বার্তা\nहिंदी संदेश\nEnglish message"
    finally:
        engine.dispose()


def test_invalid_email_preserves_values_and_shows_field_error(tmp_path):
    client, _, engine = make_client(tmp_path)
    try:
        csrf_header(client)
        response = client.post(
            "/tickets",
            data={
                "name": "Ada",
                "email": "not-an-email",
                "subject": "Question",
                "body": "Please help",
            },
        )
        assert response.status_code == 422
        assert 'value="Ada"' in response.text
        assert 'value="not-an-email"' in response.text
        assert "valid email" in response.text
    finally:
        engine.dispose()


def test_blank_and_oversized_values_are_rejected_with_values_preserved(tmp_path):
    client, _, engine = make_client(tmp_path)
    try:
        csrf_header(client)
        response = client.post(
            "/tickets",
            data={
                "name": " ",
                "email": "a@example.com",
                "subject": "",
                "body": "x" * 10001,
            },
        )
        assert response.status_code == 422
        assert "must not be blank" in response.text
        assert "must be at most 10000 characters" in response.text
        assert "x" * 10001 in response.text
    finally:
        engine.dispose()


def test_persistence_failure_has_no_confirmation_or_internal_error(
    tmp_path, monkeypatch
):
    client, factory, engine = make_client(tmp_path)
    monkeypatch.setattr("helpdesk.tickets.public.get_session_factory", lambda: factory)
    try:
        csrf_header(client)
        with session_scope(factory) as session:
            session.query(Queue).delete()
        response = client.post(
            "/tickets",
            data={
                "name": "Ada",
                "email": "ada@example.com",
                "subject": "Question",
                "body": "Please help",
            },
        )
        assert response.status_code == 503
        assert "couldn't submit" in response.text
        assert "active triage" not in response.text
        assert "Your support request was submitted." not in response.text
    finally:
        engine.dispose()


def test_customer_html_is_escaped(tmp_path, monkeypatch):
    client, factory, engine = make_client(tmp_path)
    monkeypatch.setattr("helpdesk.tickets.public.get_session_factory", lambda: factory)
    try:
        csrf_header(client)
        response = client.post(
            "/tickets",
            data={
                "name": '<script>alert("x")</script>',
                "email": "not-an-email",
                "subject": "<b>Question</b>",
                "body": "<img src=x onerror=alert(1)>",
            },
        )
        assert response.status_code == 422
        assert "<script>" not in response.text
        assert "&lt;script&gt;" in response.text
    finally:
        engine.dispose()
