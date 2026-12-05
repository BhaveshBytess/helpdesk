"""Pure routing-rule evaluation and deterministic default-rule seeding."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import db
from .models import (
    Category,
    Language,
    LanguageForm,
    Queue,
    RoutingRule,
    Script,
    Urgency,
)

CONDITION_FIELDS = ("language", "language_form", "script", "category", "urgency")
_VALID_VALUES = {
    "language": frozenset(member.value for member in Language),
    "language_form": frozenset(member.value for member in LanguageForm),
    "script": frozenset(member.value for member in Script),
    "category": frozenset(member.value for member in Category),
    "urgency": frozenset(member.value for member in Urgency),
}
DEFAULT_RULES = (
    ("default:billing", 100, "billing"),
    ("default:technical", 200, "technical"),
    ("default:security", 300, "security"),
    ("default:account", 400, "account"),
    ("default:other", 500, "other"),
)


class RoutingConditionError(ValueError):
    """Raised when a rule contains conditions outside the routing contract."""


class RoutingSeedError(RuntimeError):
    """Raised when default rules cannot be seeded safely."""


@dataclass(frozen=True)
class RoutingResult:
    """The complete, persistence-free outcome of one routing evaluation."""

    selected_queue_id: int | None
    matched_rule_id: int | None
    reason: str

    @property
    def queue_id(self) -> int | None:
        """Compatibility alias for callers that use the model field name."""

        return self.selected_queue_id


def validate_conditions(conditions: Mapping[str, Any]) -> dict[str, list[str]]:
    """Validate and normalize a routing condition object.

    Enum instances are accepted at the boundary for convenient Python callers,
    while the stored representation remains JSON-compatible strings.
    """

    if not isinstance(conditions, Mapping):
        raise RoutingConditionError("conditions must be an object")

    unknown = set(conditions) - set(CONDITION_FIELDS)
    if unknown:
        raise RoutingConditionError(f"unknown condition fields: {sorted(unknown)}")

    normalized: dict[str, list[str]] = {}
    for field, raw_values in conditions.items():
        if not isinstance(raw_values, list) or not raw_values:
            raise RoutingConditionError(
                f"condition field {field!r} must be a nonempty list"
            )
        values = [_condition_value(value) for value in raw_values]
        invalid = sorted(set(values) - _VALID_VALUES[field])
        if invalid:
            raise RoutingConditionError(f"invalid values for {field!r}: {invalid}")
        normalized[field] = values
    return normalized


def evaluate_routing(
    classification: Mapping[str, Any] | Any,
    rules: Iterable[RoutingRule],
    queues: Iterable[Queue],
) -> RoutingResult:
    """Select a queue without changing the database or invoking classifiers.

    Enabled rules are sorted by priority and then persistent ID. Conditions
    combine with AND across fields and OR within each field. Ineligible
    destinations are ignored before the first-match decision.
    """

    active_queues = {queue.id: queue for queue in queues if bool(queue.is_active)}
    ordered_rules = sorted(
        (rule for rule in rules if bool(rule.enabled)),
        key=lambda rule: (rule.priority, rule.id),
    )
    for rule in ordered_rules:
        conditions = validate_conditions(rule.conditions)
        destination = active_queues.get(rule.queue_id)
        if destination is None:
            continue
        if _matches(classification, conditions):
            return RoutingResult(destination.id, rule.id, "matched_rule")

    triage = next(
        (queue for queue in active_queues.values() if queue.slug == "triage"), None
    )
    if triage is None:
        return RoutingResult(None, None, "triage_unavailable")
    return RoutingResult(triage.id, None, "fallback_triage")


def evaluate_routing_from_session(
    session: Session, classification: Mapping[str, Any] | Any
) -> RoutingResult:
    """Evaluate against rules and queues loaded from an existing session."""

    return evaluate_routing(
        classification,
        session.scalars(select(RoutingRule)).all(),
        session.scalars(select(Queue)).all(),
    )


def seed_default_rules(factory: sessionmaker[Session]) -> int:
    """Insert missing deterministic rules and return the number inserted.

    Existing rules with a canonical default name are left untouched, including
    administrator customizations. No rule is updated or deleted.
    """

    with db.session_scope(factory) as session:
        queues = {queue.slug: queue for queue in session.scalars(select(Queue)).all()}
        missing = [slug for _, _, slug in DEFAULT_RULES if slug not in queues]
        if missing:
            raise RoutingSeedError(
                "default routing queues are missing: " + ", ".join(missing)
            )

        existing_names = set(
            session.scalars(
                select(RoutingRule.name).where(
                    RoutingRule.name.in_(name for name, _, _ in DEFAULT_RULES)
                )
            ).all()
        )
        inserted = 0
        for name, priority, slug in DEFAULT_RULES:
            if name in existing_names:
                continue
            session.add(
                RoutingRule(
                    name=name,
                    priority=priority,
                    enabled=True,
                    conditions={"category": [slug]},
                    queue_id=queues[slug].id,
                )
            )
            inserted += 1
        return inserted


# The longer name is useful at call sites that distinguish queue and rule
# initialization, while retaining one implementation.
initialize_routing_rules = seed_default_rules


def _enum_value(value: Any) -> str:
    return str(value.value) if hasattr(value, "value") else value


def _condition_value(value: Any) -> str:
    """Return a condition value or reject non-string/non-enum input."""

    if isinstance(value, Enum):
        value = value.value
    if not isinstance(value, str):
        raise RoutingConditionError("condition values must be strings or enum values")
    return value


def _value(source: Mapping[str, Any] | Any, field: str) -> Any:
    if isinstance(source, Mapping):
        return source.get(field)
    return getattr(source, field, None)


def _matches(
    classification: Mapping[str, Any] | Any, conditions: Mapping[str, list[str]]
) -> bool:
    return all(
        _enum_value(_value(classification, field)) in values
        for field, values in conditions.items()
    )
