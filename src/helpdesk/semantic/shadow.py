"""Read-only shadow execution for comparing semantic and live classifications."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from .classifier import (
    SemanticClassification,
    SemanticClassificationResult,
    SemanticClassifier,
    SemanticFailure,
    SemanticValidationError,
)


class SemanticProvider(Protocol):
    def classify(self, subject: str, message: str) -> SemanticClassificationResult: ...


@dataclass(frozen=True)
class SemanticShadowResult:
    statistical_result: Any
    policy_outcome: Any
    semantic_result: SemanticClassification | None
    validation: SemanticValidationError | None
    disagreement: bool
    proposed_policy_outcome: str | None
    latency_ms: float
    failure: SemanticFailure | None


def proposed_policy_outcome(
    semantic_result: SemanticClassification,
) -> str:
    if semantic_result.incident_state == "active_or_unresolved":
        return "security_escalation"
    if semantic_result.incident_state == "suspected":
        return "security_review"
    if semantic_result.requires_human_review:
        return "human_review"
    return "ordinary"


def run_semantic_shadow(
    subject: str,
    message: str,
    provider: SemanticProvider | SemanticClassifier,
    *,
    statistical_result: Any,
    policy_outcome: Any,
) -> SemanticShadowResult:
    """Run semantic inference for evidence only; never invoke live routing."""

    try:
        result = provider.classify(subject, message)
    except Exception:
        # A shadow failure must not affect the live decision path.
        return SemanticShadowResult(
            statistical_result=statistical_result,
            policy_outcome=policy_outcome,
            semantic_result=None,
            validation=None,
            disagreement=False,
            proposed_policy_outcome=None,
            latency_ms=0.0,
            failure=SemanticFailure(
                "shadow_failure", "Semantic shadow execution failed.", False
            ),
        )

    semantic = result.classification
    proposed = proposed_policy_outcome(semantic) if semantic else None
    disagreement = _classification_disagrees(statistical_result, semantic)
    if semantic is not None:
        current_policy = _policy_action(policy_outcome)
        disagreement = disagreement or (
            current_policy is not None and current_policy != proposed
        )
    return SemanticShadowResult(
        statistical_result=statistical_result,
        policy_outcome=policy_outcome,
        semantic_result=semantic,
        validation=result.validation_error,
        disagreement=disagreement,
        proposed_policy_outcome=proposed,
        latency_ms=result.latency_ms,
        failure=result.failure,
    )


def _classification_disagrees(
    statistical_result: Any, semantic: SemanticClassification | None
) -> bool:
    if statistical_result is None or semantic is None:
        return False
    fields = ("language", "language_form", "category", "urgency")
    return any(
        _value(statistical_result, field) is not None
        and _value(statistical_result, field) != getattr(semantic, field)
        for field in fields
    )


def _policy_action(policy_outcome: Any) -> str | None:
    if isinstance(policy_outcome, str):
        return policy_outcome
    return _value(policy_outcome, "action")


def _value(value: Any, field_name: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(field_name)
    return getattr(value, field_name, None)
