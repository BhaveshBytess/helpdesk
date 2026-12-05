"""Unified raw-classification, policy, confidence, and routing decisions."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ..models import Queue, RoutingRule
from ..routing import evaluate_routing
from .category import CategoryPrediction, CharacterNgramCategoryClassifier
from .confidence import ConfidenceDecision, ConfidencePolicy
from .incident_policy import IncidentPolicyDecision, decide_incident_policy
from .language import (
    HybridLanguageClassifier,
    LanguagePrediction,
)
from .severity import assess_severity
from .urgency import (
    RemediatedUrgencyClassifier,
    UrgencyPrediction,
    load_frozen_train_development,
)


@dataclass(frozen=True)
class RawClassification:
    """Immutable model output; policy never rewrites these values."""

    language: str
    language_form: str
    script: str
    category: str
    urgency: str
    language_confidence: float
    category_confidence: float
    urgency_confidence: float
    model_version: str
    urgency_scores: tuple[tuple[str, float], ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class EffectiveClassification:
    language: str | None
    language_form: str | None
    script: str | None
    category: str | None
    urgency: str | None


@dataclass(frozen=True)
class ClassificationDecision:
    raw: RawClassification | None
    effective: EffectiveClassification
    destination_queue_id: int | None
    matched_rule_id: int | None
    reason_code: str
    human_reason: str
    automatic_classification_succeeded: bool
    security_escalation: bool
    security_review_required: bool
    confidence: ConfidenceDecision | None = None
    policy: IncidentPolicyDecision | None = None
    operational_priority: str = "normal"
    operational_priority_provisional: bool = False
    severity_review_required: bool = False


class ClassificationFailure(RuntimeError):
    """Raised only for controlled failures with no safe persistence route."""


class UnifiedClassifier:
    """Fit the selected candidates using only frozen train records."""

    def __init__(self, train_records: list[dict[str, object]] | None = None) -> None:
        if train_records is None:
            root = Path(__file__).resolve().parents[3]
            train_records, _ = load_frozen_train_development(
                root / "data" / "tickets.jsonl", root / "data" / "splits.json"
            )
        self.language = HybridLanguageClassifier().fit(train_records)
        self.category = CharacterNgramCategoryClassifier().fit(train_records)
        self.urgency = RemediatedUrgencyClassifier().fit(train_records)

    def predict(self, subject: str, body: str) -> RawClassification:
        language: LanguagePrediction = self.language.predict(subject, body)
        category: CategoryPrediction = self.category.predict(subject, body)
        urgency: UrgencyPrediction = self.urgency.predict(subject, body)
        return RawClassification(
            language=language.language,
            language_form=language.language_form,
            script=language.script,
            category=category.category,
            urgency=urgency.urgency,
            language_confidence=language.language_confidence,
            category_confidence=category.category_confidence,
            urgency_confidence=urgency.urgency_confidence,
            model_version=";".join(
                (language.model_version, category.model_version, urgency.model_version)
            ),
            urgency_scores=urgency.score_vector,
        )


_default_classifier: UnifiedClassifier | None = None


def default_classifier() -> UnifiedClassifier:
    """Return the process-local classifier fitted only on frozen train data."""

    global _default_classifier
    if _default_classifier is None:
        _default_classifier = UnifiedClassifier()
    return _default_classifier


def decide(
    subject: str,
    body: str,
    *,
    queues: list[Queue],
    rules: list[RoutingRule],
    classifier: UnifiedClassifier | None = None,
) -> ClassificationDecision:
    """Compose raw prediction, policy, confidence, and pure routing."""

    active = {queue.slug: queue for queue in queues if queue.is_active}
    security_id = active.get("security").id if active.get("security") else None
    triage_id = active.get("triage").id if active.get("triage") else None
    policy: IncidentPolicyDecision | None = None
    raw: RawClassification | None = None
    try:
        raw = (classifier or default_classifier()).predict(subject, body)
    except Exception:
        # Inference failures are safe to preserve only on active triage.  The
        # incident policy still runs first so a security signal cannot be
        # hidden by a model failure.
        policy = decide_incident_policy(
            subject,
            body,
            security_queue_id=security_id,
            triage_queue_id=triage_id,
        )
        if policy.action in {"security_escalation", "security_review"}:
            return _policy_decision(policy, None)
        if policy.action == "controlled_failure":
            raise ClassificationFailure(policy.reason_code) from None
        if triage_id is None:
            raise ClassificationFailure("triage_queue_unavailable") from None
        return ClassificationDecision(
            raw=None,
            effective=EffectiveClassification(None, None, None, None, None),
            destination_queue_id=triage_id,
            matched_rule_id=None,
            reason_code="classification_failed",
            human_reason=(
                "Classification could not safely identify supported script; "
                "sent to triage."
            ),
            automatic_classification_succeeded=False,
            security_escalation=False,
            security_review_required=False,
        )

    policy = decide_incident_policy(
        subject,
        body,
        security_queue_id=security_id,
        triage_queue_id=triage_id,
        language_form=raw.language_form,
    )
    if policy.action in {"security_escalation", "security_review"}:
        return _policy_decision(policy, raw)
    if policy.action == "controlled_failure":
        raise ClassificationFailure(policy.reason_code) from None

    confidence = ConfidencePolicy().evaluate(
        subject,
        body,
        raw,
        urgency_required=_urgency_affects_routing(rules, queues),
    )
    review_reason = _policy_review_reason(policy)
    if review_reason is None and _model_only_security_prediction(raw, policy):
        review_reason = "model_security_requires_human_route_confirmation"
    if review_reason is not None:
        confidence = ConfidenceDecision(
            False,
            review_reason,
            confidence.thresholds,
            {
                **confidence.flags,
                review_reason: True,
            },
        )
    effective = EffectiveClassification(
        raw.language,
        raw.language_form,
        raw.script,
        raw.category,
        raw.urgency,
    )
    if not confidence.eligible:
        if triage_id is None:
            raise ClassificationFailure("triage_queue_unavailable") from None
        severity = assess_severity(
            raw,
            automatic=False,
            destination_is_triage=True,
        )
        return ClassificationDecision(
            raw=raw,
            effective=effective,
            destination_queue_id=triage_id,
            matched_rule_id=None,
            reason_code=confidence.reason_code,
            human_reason=_abstention_reason(confidence.reason_code),
            automatic_classification_succeeded=False,
            security_escalation=False,
            security_review_required=bool(
                confidence.flags.get("security_signal_requires_review", False)
            ),
            confidence=confidence,
            policy=policy,
            operational_priority=severity.operational_priority,
            operational_priority_provisional=severity.provisional,
            severity_review_required=severity.review_required,
        )

    routing = evaluate_routing(
        {
            "language": effective.language,
            "language_form": effective.language_form,
            "script": effective.script,
            "category": effective.category,
            "urgency": effective.urgency,
        },
        rules,
        queues,
    )
    if routing.selected_queue_id is None:
        raise ClassificationFailure(routing.reason)
    severity = assess_severity(
        raw,
        automatic=True,
        destination_is_triage=routing.selected_queue_id == triage_id,
    )
    decision_reason = (
        confidence.reason_code
        if confidence.reason_code == "urgency_requires_review"
        else routing.reason
    )
    return ClassificationDecision(
        raw=raw,
        effective=effective,
        destination_queue_id=routing.selected_queue_id,
        matched_rule_id=routing.matched_rule_id,
        reason_code=decision_reason,
        human_reason=(
            (
                "Destination was selected without an urgency-sensitive rule; "
                "urgency remains below its review threshold."
            )
            if confidence.reason_code == "urgency_requires_review"
            else (
                "Matched the first eligible administrator routing rule."
                if routing.matched_rule_id is not None
                else "No eligible administrator rule matched; sent to active triage."
            )
        ),
        automatic_classification_succeeded=True,
        security_escalation=False,
        security_review_required=False,
        confidence=confidence,
        policy=policy,
        operational_priority=severity.operational_priority,
        operational_priority_provisional=severity.provisional,
        severity_review_required=severity.review_required,
    )


def _urgency_affects_routing(
    rules: Iterable[RoutingRule], queues: Iterable[Queue]
) -> bool:
    """Conservatively detect whether an active rule can inspect urgency."""
    active_queue_ids = {queue.id for queue in queues if queue.is_active}
    for rule in rules:
        conditions = rule.conditions
        if (
            rule.enabled
            and rule.queue_id in active_queue_ids
            and isinstance(conditions, Mapping)
            and "urgency" in conditions
        ):
            return True
    return False


def _policy_review_reason(policy: IncidentPolicyDecision | None) -> str | None:
    """Return a review reason without conflating impact and security signals."""

    if policy is None:
        return None
    if not (policy.flags.get("active_or_ongoing") or policy.flags.get("impact_signal")):
        return None
    if any(
        policy.flags.get(flag)
        for flag in (
            "quoted",
            "advice_or_hypothetical",
            "historical_or_resolved",
            "authorized_activity",
            "negated_event",
        )
    ):
        return None
    if (
        policy.flags.get("threat_signal")
        or policy.flags.get("security_activity")
        or policy.flags.get("suspicion_signal")
    ):
        return "security_signal_requires_review"
    return "operational_impact_requires_review"


def _abstention_reason(reason_code: str) -> str:
    messages = {
        "security_signal_requires_review": (
            "Security-related activity requires human review; automatic "
            "assignment abstained to triage."
        ),
        "operational_impact_requires_review": (
            "Operational impact requires human review; automatic assignment "
            "abstained to triage."
        ),
        "model_security_requires_human_route_confirmation": (
            "The model predicted Security without incident evidence; explicit "
            "human route confirmation is required."
        ),
        "urgency_routing_uncertain": (
            "Urgency is below its routing threshold; automatic assignment "
            "abstained to triage."
        ),
    }
    return messages.get(
        reason_code,
        "Classification was retained as evidence but automatic assignment "
        "abstained to triage.",
    )


def _model_only_security_prediction(
    raw: RawClassification | None, policy: IncidentPolicyDecision | None
) -> bool:
    """Treat a model Security category as a proposal until a human confirms it."""

    return (
        raw is not None
        and raw.category == "security"
        and (policy is None or policy.action == "ordinary")
    )


def _policy_decision(
    policy: IncidentPolicyDecision, raw: RawClassification | None
) -> ClassificationDecision:
    if policy.destination_queue_id is None:
        raise ClassificationFailure(policy.reason_code)
    if policy.action == "security_escalation":
        effective = (
            EffectiveClassification(
                raw.language,
                raw.language_form,
                raw.script,
                "security",
                "urgent",
            )
            if raw
            else EffectiveClassification(None, None, None, None, None)
        )
        reason = (
            "Confirmed active security incident escalated before confidence gating."
        )
        escalation = True
        review = False
    else:
        effective = (
            EffectiveClassification(
                raw.language,
                raw.language_form,
                raw.script,
                "security",
                "high",
            )
            if raw
            else EffectiveClassification(None, None, None, None, None)
        )
        reason = "Suspected security incident sent to triage for human review."
        escalation = False
        review = True
    severity = assess_severity(
        raw,
        automatic=raw is not None,
        destination_is_triage=policy.action != "security_escalation",
        security_escalation=escalation,
        security_review_required=review,
    )
    return ClassificationDecision(
        raw=raw,
        effective=effective,
        destination_queue_id=policy.destination_queue_id,
        matched_rule_id=None,
        reason_code=policy.reason_code,
        human_reason=reason,
        automatic_classification_succeeded=raw is not None,
        security_escalation=escalation,
        security_review_required=review,
        policy=policy,
        operational_priority=severity.operational_priority,
        operational_priority_provisional=severity.provisional,
        severity_review_required=severity.review_required,
    )
