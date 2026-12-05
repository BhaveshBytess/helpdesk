from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from helpdesk import routing
from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import Queue, RoutingRule
from helpdesk.routing_admin import (
    DestinationQueueError,
    RoutingAdminError,
    RoutingRuleInput,
    create_rule,
    set_rule_enabled,
    update_rule,
)
from helpdesk.tickets.routing_admin import router
from helpdesk.web import get_session_factory
from tests.integration.auth_helpers import csrf_header


@pytest.fixture
def factory(tmp_path: Path):
    engine = create_db_engine(tmp_path / "routing-admin.sqlite")
    create_schema(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as session:
        session.add_all(
            Queue(slug=slug, name=slug.title(), is_active=True)
            for slug in (
                "billing",
                "technical",
                "security",
                "account",
                "other",
                "triage",
            )
        )
    yield factory
    engine.dispose()


def _queue(factory, slug: str) -> Queue:
    with factory() as session:
        return session.scalar(select(Queue).where(Queue.slug == slug))


def _rule(factory, name: str) -> RoutingRule:
    with factory() as session:
        return session.scalar(select(RoutingRule).where(RoutingRule.name == name))


def _input(factory, *, name="custom", priority=10, queue="billing", conditions=None):
    return RoutingRuleInput(
        name=name,
        priority=priority,
        queue_id=_queue(factory, queue).id,
        conditions={"category": ["billing"]} if conditions is None else conditions,
    )


def test_create_edit_disable_and_priority(factory):
    rule = create_rule(factory, _input(factory))
    assert rule.priority == 10
    assert rule.enabled is True

    edited = update_rule(
        factory,
        rule.id,
        _input(
            factory,
            name="edited",
            priority=3,
            queue="technical",
            conditions={"urgency": ["urgent"]},
        ),
    )
    assert edited.name == "edited"
    assert edited.priority == 3
    assert edited.queue_id == _queue(factory, "technical").id
    assert set_rule_enabled(factory, rule.id, False).enabled is False


@pytest.mark.parametrize(
    "conditions",
    [
        {"unknown": ["value"]},
        {"category": ["not-an-enum"]},
        {"category": []},
        {"category": ["billing", "billing"]},
        {"category": [{"nested": "value"}]},
        {"category": ["billing", {"nested": "value"}]},
        {"category": [None]},
        {"category": [1]},
    ],
)
def test_invalid_conditions_are_rejected(factory, conditions):
    with pytest.raises(RoutingAdminError):
        create_rule(factory, _input(factory, conditions=conditions))


def test_blank_bounded_and_numeric_values_are_rejected(factory):
    with pytest.raises(RoutingAdminError):
        create_rule(factory, _input(factory, name="   "))
    with pytest.raises(RoutingAdminError):
        create_rule(factory, _input(factory, name="x" * 161))
    with pytest.raises(RoutingAdminError):
        create_rule(factory, _input(factory, priority=-1))
    with pytest.raises(RoutingAdminError):
        create_rule(factory, _input(factory, priority=2_147_483_648))


def test_inactive_destination_is_rejected(factory):
    with session_scope(factory) as session:
        session.scalar(select(Queue).where(Queue.slug == "billing")).is_active = False
    with pytest.raises(DestinationQueueError):
        create_rule(factory, _input(factory))


def test_missing_destination_is_rejected(factory):
    with pytest.raises(DestinationQueueError):
        create_rule(
            factory,
            RoutingRuleInput("missing", 1, {"category": ["billing"]}, 999),
        )


def test_catch_all_is_supported_and_evaluates(factory):
    rule = create_rule(factory, _input(factory, conditions={}))
    with factory() as session:
        result = routing.evaluate_routing_from_session(session, {"category": "other"})
    assert result.matched_rule_id == rule.id


def test_reseed_is_idempotent_and_preserves_customization(factory):
    assert routing.seed_default_rules(factory) == 5
    custom = _rule(factory, "default:billing")
    with session_scope(factory) as session:
        custom = session.get(RoutingRule, custom.id)
        custom.priority = 999
        custom.conditions = {"urgency": ["urgent"]}
    assert routing.seed_default_rules(factory) == 0
    with factory() as session:
        preserved = session.get(RoutingRule, custom.id)
        assert preserved.priority == 999
        assert preserved.conditions == {"urgency": ["urgent"]}


def test_admin_router_supports_listing_and_create_with_temporary_sqlite(factory):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session_factory] = lambda: factory
    client = TestClient(app)
    queue_id = _queue(factory, "billing").id
    token = csrf_header(client, "/admin/routing-rules")
    response = client.post(
        "/admin/routing-rules",
        data={
            "name": "web rule",
            "priority": "7",
            "queue_id": str(queue_id),
            "conditions": '{"category":["billing"]}',
            "enabled": "on",
            "csrf_token": token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    page = client.get("/admin/routing-rules")
    assert "web rule" in page.text
    assert 'aria-label="Edit routing rule: web rule"' in page.text
    assert 'aria-label="Disable routing rule: web rule"' in page.text
    assert 'class="table-wrap routing-rules-table"' in page.text


def test_admin_route_rejects_malformed_json_condition_values(factory):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session_factory] = lambda: factory
    client = TestClient(app)
    queue_id = _queue(factory, "billing").id
    token = csrf_header(client, "/admin/routing-rules")

    response = client.post(
        "/admin/routing-rules",
        data={
            "name": "malformed",
            "priority": "7",
            "queue_id": str(queue_id),
            "conditions": '{"category":[{"nested":"value"}]}',
            "enabled": "on",
            "csrf_token": token,
        },
    )

    assert response.status_code == 422
    assert "condition values must be strings or enum values" in response.text
    assert _rule(factory, "malformed") is None


def test_security_precedence_boundary_is_visible_and_not_changed_by_admin(factory):
    rule = create_rule(
        factory,
        _input(factory, queue="other", conditions={"category": ["security"]}),
    )
    # The ordinary evaluator can report an administrator match, but the
    # production B02 decision boundary must run security policy first.
    with factory() as session:
        result = routing.evaluate_routing_from_session(
            session, {"category": "security"}
        )
    assert result.matched_rule_id == rule.id
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session_factory] = lambda: factory
    page = TestClient(app).get("/admin/routing-rules")
    page_text = " ".join(page.text.split())
    assert "security policy before ordinary administrator rules" in page_text
    assert "cannot bypass that escalation" in page_text
