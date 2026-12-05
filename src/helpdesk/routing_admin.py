"""Administration boundary for persisted routing rules.

This module deliberately does not evaluate rules.  It validates administrator
input, persists only rules targeting active queues, and leaves precedence
between security policy and ordinary routing to the production decision
boundary.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from . import db
from .audit import record_audit
from .models import (
    Category,
    Language,
    LanguageForm,
    Queue,
    RoutingRule,
    Script,
    Urgency,
)
from .routing import RoutingConditionError, validate_conditions

MIN_PRIORITY = 0
MAX_PRIORITY = 2_147_483_647
MAX_NAME_LENGTH = 160
DEVELOPMENT_ACTOR = "development-actor"


class RoutingAdminError(ValueError):
    """Base error for rejected routing-rule administration input."""


class RoutingRuleNotFoundError(RoutingAdminError):
    """Raised when an administrator edits a rule that does not exist."""


class DestinationQueueError(RoutingAdminError):
    """Raised when a rule destination is missing or inactive."""


@dataclass(frozen=True)
class RoutingRuleInput:
    name: str
    priority: int
    conditions: Mapping[str, Any]
    queue_id: int
    enabled: bool = True


def condition_values() -> dict[str, tuple[str, ...]]:
    """Return the supported condition fields and their exact enum values."""

    return {
        "language": tuple(member.value for member in Language),
        "language_form": tuple(member.value for member in LanguageForm),
        "script": tuple(member.value for member in Script),
        "category": tuple(member.value for member in Category),
        "urgency": tuple(member.value for member in Urgency),
    }


def list_rules(factory: sessionmaker[Session]) -> list[RoutingRule]:
    """Return rules in the precedence order shown to administrators."""

    with factory() as session:
        return list(
            session.scalars(
                select(RoutingRule)
                .order_by(RoutingRule.priority, RoutingRule.id)
                .options(selectinload(RoutingRule.queue))
            ).all()
        )


def list_destination_queues(factory: sessionmaker[Session]) -> list[Queue]:
    """Return active queues eligible as rule destinations."""

    with factory() as session:
        return list(
            session.scalars(
                select(Queue)
                .where(Queue.is_active.is_(True))
                .order_by(Queue.name, Queue.slug)
            ).all()
        )


def create_rule(
    factory: sessionmaker[Session],
    rule_input: RoutingRuleInput,
    *,
    actor: str = DEVELOPMENT_ACTOR,
) -> RoutingRule:
    """Validate and create one routing rule."""

    _validate_input(rule_input)
    _validate_actor(actor)
    with db.session_scope(factory) as session:
        queue = _active_queue(session, rule_input.queue_id)
        rule = RoutingRule(
            name=_normalise_name(rule_input.name),
            priority=rule_input.priority,
            enabled=rule_input.enabled,
            conditions=_normalise_conditions(rule_input.conditions),
            queue_id=queue.id,
        )
        session.add(rule)
        session.flush()
        record_audit(
            session,
            actor=actor,
            action="routing_rule_created",
            entity_type="routing_rule",
            entity_id=rule.id,
            details={"name": rule.name, "queue_id": rule.queue_id},
        )
        return rule


def update_rule(
    factory: sessionmaker[Session],
    rule_id: int,
    rule_input: RoutingRuleInput,
    *,
    actor: str = DEVELOPMENT_ACTOR,
) -> RoutingRule:
    """Validate and replace the editable fields of one routing rule."""

    _validate_input(rule_input)
    _validate_actor(actor)
    with db.session_scope(factory) as session:
        rule = session.get(RoutingRule, rule_id)
        if rule is None:
            raise RoutingRuleNotFoundError(f"routing rule {rule_id} was not found")
        queue = _active_queue(session, rule_input.queue_id)
        rule.name = _normalise_name(rule_input.name)
        rule.priority = rule_input.priority
        rule.enabled = rule_input.enabled
        rule.conditions = _normalise_conditions(rule_input.conditions)
        rule.queue_id = queue.id
        session.flush()
        record_audit(
            session,
            actor=actor,
            action="routing_rule_updated",
            entity_type="routing_rule",
            entity_id=rule.id,
            details={"name": rule.name, "queue_id": rule.queue_id},
        )
        return rule


def set_rule_enabled(
    factory: sessionmaker[Session],
    rule_id: int,
    enabled: bool,
    *,
    actor: str = DEVELOPMENT_ACTOR,
) -> RoutingRule:
    """Enable or disable a rule without deleting it."""

    _validate_actor(actor)
    with db.session_scope(factory) as session:
        rule = session.get(RoutingRule, rule_id)
        if rule is None:
            raise RoutingRuleNotFoundError(f"routing rule {rule_id} was not found")
        rule.enabled = bool(enabled)
        session.flush()
        record_audit(
            session,
            actor=actor,
            action="routing_rule_enabled" if rule.enabled else "routing_rule_disabled",
            entity_type="routing_rule",
            entity_id=rule.id,
            details={"enabled": rule.enabled},
        )
        return rule


def _validate_input(rule_input: RoutingRuleInput) -> None:
    name = _normalise_name(rule_input.name)
    if not name:
        raise RoutingAdminError("rule name must not be blank")
    if not isinstance(rule_input.priority, int) or isinstance(
        rule_input.priority, bool
    ):
        raise RoutingAdminError("priority must be an integer")
    if not MIN_PRIORITY <= rule_input.priority <= MAX_PRIORITY:
        raise RoutingAdminError(
            f"priority must be between {MIN_PRIORITY} and {MAX_PRIORITY}"
        )
    try:
        validate_conditions(rule_input.conditions)
    except RoutingConditionError as exc:
        raise RoutingAdminError(str(exc)) from exc
    if not isinstance(rule_input.queue_id, int) or isinstance(
        rule_input.queue_id, bool
    ):
        raise DestinationQueueError("destination queue is invalid")


def _validate_actor(actor: str) -> None:
    if actor == DEVELOPMENT_ACTOR:
        return
    if not isinstance(actor, str) or not actor.startswith("user:") or len(actor) <= 5:
        raise RoutingAdminError("actor identity is not trusted")


def _normalise_name(name: str) -> str:
    if not isinstance(name, str):
        raise RoutingAdminError("rule name must be text")
    value = name.strip()
    if not value:
        raise RoutingAdminError("rule name must not be blank")
    if len(value) > MAX_NAME_LENGTH:
        raise RoutingAdminError(
            f"rule name must be at most {MAX_NAME_LENGTH} characters"
        )
    return value


def _normalise_conditions(conditions: Mapping[str, Any]) -> dict[str, list[str]]:
    normalized = validate_conditions(conditions)
    for field, values in normalized.items():
        if len(values) != len(set(values)):
            raise RoutingAdminError(f"duplicate values for condition field {field!r}")
    return normalized


def _active_queue(session: Session, queue_id: int) -> Queue:
    queue = session.get(Queue, queue_id)
    if queue is None or not queue.is_active:
        raise DestinationQueueError("destination queue must exist and be active")
    return queue
