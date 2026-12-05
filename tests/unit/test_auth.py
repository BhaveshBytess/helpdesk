import re
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.requests import Request

from helpdesk.auth.actors import DEVELOPMENT_ACTOR, ActorResolutionError, resolve_actor
from helpdesk.auth.dependencies import get_auth_session_factory
from helpdesk.auth.middleware import AuthenticationMiddleware, required_capability
from helpdesk.auth.models import AuthBase, AuthSession, UserAccount
from helpdesk.auth.passwords import PasswordHasher
from helpdesk.auth.routes import router
from helpdesk.auth.service import (
    AccountService,
    AuthenticationError,
    Capability,
    LastAdministratorError,
    Role,
    has_capability,
)
from helpdesk.db import create_db_engine, create_session_factory
from helpdesk.security import CSRF_COOKIE_NAME


@pytest.fixture
def factory(tmp_path):
    engine = create_db_engine(tmp_path / "auth.sqlite")
    AuthBase.metadata.create_all(engine)
    factory = create_session_factory(engine)
    yield factory
    engine.dispose()


def test_password_hashes_are_salted_and_verifiable():
    hasher = PasswordHasher()

    first = hasher.hash("correct horse battery staple")
    second = hasher.hash("correct horse battery staple")

    assert first != second
    assert hasher.verify("correct horse battery staple", first)
    assert not hasher.verify("wrong password", first)
    assert not hasher.verify("correct horse battery staple", "not-a-hash")


def test_account_service_authenticates_generically_and_persists_role(factory):
    service = AccountService(factory)
    account = service.create_account(
        "Agent@example.com",
        "correct horse battery staple",
        role=Role.AGENT,
        display_name="Support Agent",
    )

    assert account.email == "agent@example.com"
    assert account.role == Role.AGENT.value
    assert service.authenticate("missing@example.com", "wrong password") is None
    assert service.authenticate("agent@example.com", "wrong password") is None
    authenticated = service.authenticate(
        "AGENT@example.com", "correct horse battery staple"
    )
    assert authenticated is not None
    assert authenticated.id == account.id

    with pytest.raises(AuthenticationError, match="invalid email or password"):
        service.require_authentication("agent@example.com", "wrong password")

    service.deactivate_account(account.id)
    assert (
        service.authenticate("agent@example.com", "correct horse battery staple")
        is None
    )


def test_sessions_are_opaque_expiring_and_revocable(factory):
    service = AccountService(factory)
    account = service.create_account(
        "agent@example.com", "correct horse battery staple", role=Role.AGENT
    )

    token, session = service.create_session(account)
    assert len(token) >= 32
    assert token != session.token_hash
    assert service.resolve_session(token) is not None

    service.revoke_session(token)
    assert service.resolve_session(token) is None

    expired_token, expired = service.create_session(
        account, lifetime=timedelta(seconds=-1)
    )
    assert expired.expires_at < expired.created_at
    assert service.resolve_session(expired_token) is None


def test_disabling_account_revokes_sessions_and_last_admin_is_protected(factory):
    service = AccountService(factory)
    admin = service.create_account(
        "admin@example.com", "correct horse battery staple", role=Role.ADMIN
    )
    other_admin = service.create_account(
        "other-admin@example.com",
        "correct horse battery staple",
        role=Role.ADMIN,
    )
    token, _ = service.create_session(admin)

    service.set_role(admin.id, Role.AGENT)
    with pytest.raises(LastAdministratorError):
        service.set_role(other_admin.id, Role.AGENT)

    service.deactivate_account(admin.id)
    assert service.resolve_session(token) is None

    # A previously disabled administrator is no longer the last *active*
    # administrator and can be demoted without weakening the invariant.
    service.set_role(admin.id, Role.VIEWER)

    with pytest.raises(LastAdministratorError):
        service.deactivate_account(other_admin.id)


def test_login_logout_and_safe_redirect_use_session_cookie(factory):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_auth_session_factory] = lambda: factory
    service = AccountService(factory)
    service.create_account(
        "agent@example.com", "correct horse battery staple", role=Role.AGENT
    )

    with TestClient(app) as client:
        login_page = client.get("/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', login_page.text).group(1)
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
        response = client.post(
            "/login",
            data={
                "email": "agent@example.com",
                "password": "correct horse battery staple",
                "next": "https://evil.example/",
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/"
        assert client.cookies.get("helpdesk_session")

        response = client.get("/auth/me")
        assert response.status_code == 200
        assert response.json()["email"] == "agent@example.com"

        logout = client.post(
            "/logout",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert logout.status_code == 303
        assert client.get("/auth/me").status_code == 401


def test_capabilities_and_route_policy_fail_closed():
    account = UserAccount(
        email="agent@example.com",
        display_name="Agent",
        password_hash="not-used",
        role=Role.AGENT.value,
        is_active=True,
    )
    assert has_capability(account, Capability.EDIT_TICKETS)
    assert not has_capability(account, Capability.MANAGE_ROUTING)
    account.is_active = False
    assert not has_capability(account, Capability.EDIT_TICKETS)

    assert required_capability("/admin/routing-rules") == Capability.MANAGE_ROUTING
    assert required_capability("/agent/queues") == Capability.VIEW_INBOX
    assert required_capability("/agent/tickets/HD-1") == Capability.VIEW_INBOX
    assert (
        required_capability("/agent/tickets/HD-1/corrections")
        == Capability.EDIT_TICKETS
    )
    assert required_capability("/api/import/email") == Capability.EDIT_TICKETS
    assert required_capability("/api/future") == Capability.VIEW_INBOX
    assert required_capability("/agent/future") == Capability.VIEW_INBOX
    assert required_capability("/public") is None


def test_actor_resolution_uses_session_identity_not_request_input(factory):
    service = AccountService(factory)
    account = service.create_account(
        "agent@example.com", "correct horse battery staple", role=Role.AGENT
    )
    token, _ = service.create_session(account)
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/agent/queues",
            "headers": [(b"cookie", f"helpdesk_session={token}".encode())],
            "client": ("127.0.0.1", 1234),
        }
    )

    actor = resolve_actor(request, factory)
    assert actor.reference == f"user:{account.id}"
    assert actor.authenticated is True
    assert actor.reference != "spoofed-by-query"

    request_without_session = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/agent/queues",
            "headers": [],
            "client": ("127.0.0.1", 1234),
        }
    )
    assert (
        resolve_actor(
            request_without_session, factory, allow_development=True
        ).reference
        == DEVELOPMENT_ACTOR
    )
    with pytest.raises(ActorResolutionError):
        resolve_actor(request_without_session, factory)


def test_authentication_middleware_protects_existing_route_without_route_edits(
    factory,
):
    app = FastAPI()

    @app.get("/agent/queues")
    def queues():
        return {"ok": True}

    app.add_middleware(AuthenticationMiddleware, session_factory=factory)
    service = AccountService(factory)
    account = service.create_account(
        "viewer@example.com", "correct horse battery staple", role=Role.VIEWER
    )

    with TestClient(app) as client:
        assert client.get("/agent/queues", follow_redirects=False).status_code == 303
        token, _ = service.create_session(account)
        client.cookies.set("helpdesk_session", token)
        assert client.get("/agent/queues").status_code == 200
        assert client.post("/agent/tickets/HD-1/corrections").status_code == 403


def test_auth_models_are_registered_without_touching_shared_entity_files(factory):
    with factory() as session:
        assert session.scalar(select(UserAccount)) is None
        assert session.scalar(select(AuthSession)) is None
