from pathlib import Path

import pytest
from sqlalchemy import select

from helpdesk import routing
from helpdesk.db import (
    create_db_engine,
    create_schema,
    create_session_factory,
    session_scope,
)
from helpdesk.models import Queue, RoutingRule


@pytest.fixture
def factory(tmp_path: Path):
    engine = create_db_engine(tmp_path / "routing.sqlite")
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


def _setup(factory, rules=(), inactive=()):
    with session_scope(factory) as session:
        queues = {q.slug: q for q in session.scalars(select(Queue)).all()}
        for slug in inactive:
            queues[slug].is_active = False
        for name, priority, enabled, conditions, destination in rules:
            session.add(
                RoutingRule(
                    name=name,
                    priority=priority,
                    enabled=enabled,
                    conditions=conditions,
                    queue_id=queues[destination].id,
                )
            )


def _evaluate(factory, classification):
    with factory() as session:
        return routing.evaluate_routing_from_session(session, classification)


def test_single_multiple_and_or_conditions(factory):
    _setup(
        factory,
        [
            (
                "multi",
                10,
                True,
                {"language": ["en"], "category": ["billing", "other"]},
                "security",
            ),
        ],
    )
    result = _evaluate(factory, {"language": "en", "category": "other"})
    assert (result.selected_queue_id, result.matched_rule_id, result.reason) == (
        3,
        1,
        "matched_rule",
    )


def test_precedence_and_equal_priority_tie_use_id(factory):
    _setup(
        factory,
        [
            ("later", 20, True, {"category": ["billing"]}, "technical"),
            ("first", 10, True, {"category": ["billing"]}, "security"),
            ("tie-first", 30, True, {"category": ["billing"]}, "account"),
            ("tie-second", 30, True, {"category": ["billing"]}, "other"),
        ],
    )
    result = _evaluate(factory, {"category": "billing"})
    assert result.matched_rule_id == 2
    assert result.selected_queue_id == 3


def test_equal_priority_tie_uses_ascending_id(factory):
    _setup(
        factory,
        [
            ("first", 10, True, {"category": ["billing"]}, "security"),
            ("second", 10, True, {"category": ["billing"]}, "account"),
        ],
    )
    result = _evaluate(factory, {"category": "billing"})
    assert result.matched_rule_id == 1
    assert result.selected_queue_id == 3


def test_disabled_inactive_destination_and_catch_all(factory):
    _setup(
        factory,
        [
            ("disabled", 1, False, {"category": ["billing"]}, "billing"),
            ("inactive", 2, True, {"category": ["billing"]}, "technical"),
            ("catch-all", 3, True, {}, "security"),
        ],
        inactive=("technical",),
    )
    result = _evaluate(factory, {"category": "billing"})
    assert result.reason == "matched_rule"
    assert result.matched_rule_id == 3


@pytest.mark.parametrize(
    "conditions",
    [
        {"mood": ["happy"]},
        {"category": ["unknown"]},
        {"category": []},
        {"category": "billing"},
    ],
)
def test_invalid_conditions_are_rejected(factory, conditions):
    _setup(factory, [("bad", 1, True, conditions, "billing")])
    with pytest.raises(routing.RoutingConditionError):
        _evaluate(factory, {"category": "billing"})


def test_unmatched_fallback_and_missing_triage(factory):
    _setup(factory, [("billing", 1, True, {"category": ["billing"]}, "billing")])
    result = _evaluate(factory, {"category": "technical"})
    assert result.reason == "fallback_triage"
    with session_scope(factory) as session:
        session.query(Queue).filter(Queue.slug == "triage").update({"is_active": False})
    result = _evaluate(factory, {"category": "technical"})
    assert result == routing.RoutingResult(None, None, "triage_unavailable")


def test_default_seeder_is_idempotent_and_preserves_custom_rule(factory):
    assert routing.seed_default_rules(factory) == 5
    assert routing.seed_default_rules(factory) == 0
    with session_scope(factory) as session:
        billing = session.scalar(
            select(RoutingRule).where(RoutingRule.name == "default:billing")
        )
        billing.priority = 999
        billing.conditions = {"urgency": ["urgent"]}
    assert routing.seed_default_rules(factory) == 0
    with session_scope(factory) as session:
        billing = session.scalar(
            select(RoutingRule).where(RoutingRule.name == "default:billing")
        )
        assert billing.priority == 999
        assert billing.conditions == {"urgency": ["urgent"]}
