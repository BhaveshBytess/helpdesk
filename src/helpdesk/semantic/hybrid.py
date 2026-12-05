"""Experimental-only conservative combiner for statistical and semantic results.

This module has no application-routing or persistence dependencies.  It returns
a proposal/evidence record; callers must decide whether and how to use it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .classifier import (
    SemanticClassification,
    SemanticClassificationResult,
    SemanticValidationError,
    validate_evidence_spans,
)


@dataclass(frozen=True)
class HybridDecision:
    """A read-only proposal, retaining both raw arms separately."""

    statistical_result: Any
    semantic_result: SemanticClassification | None
    baseline_policy: Any
    proposed_policy: Any
    review_required: bool
    disagreement: bool
    reason: str
    semantic_failure: Any = None


def _get(value: Any, name: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(name)
    return getattr(value, name, None)


def _action(value: Any) -> Any:
    return _get(value, "action") or _get(value, "policy_action")


def _security_escalation(value: Any) -> bool:
    return bool(
        _get(value, "security_escalation") or _action(value) == "security_escalation"
    )


def _urgent(value: Any) -> bool:
    return _get(value, "urgency") == "urgent"


def _ordinary_route(
    statistical_result: Any, ordinary_router: Callable[[Any], Any] | None
) -> Any:
    """Delegate ordinary routing to the existing editable-rule implementation."""

    if ordinary_router is not None:
        return ordinary_router(statistical_result)
    return _action(statistical_result) or "ordinary"


def _semantic_proposal(
    semantic: SemanticClassification,
    statistical_result: Any,
    ordinary_router: Callable[[Any], Any] | None,
) -> tuple[Any, bool, str]:
    if semantic.requires_human_review or semantic.incident_state in {
        "suspected",
        "unclear",
    }:
        return "security_review", True, "semantic_uncertainty"
    if semantic.incident_state == "active_or_unresolved":
        if semantic.category == "security":
            return "security_escalation", False, "validated_active_security"
        return "security_review", True, "active_incident_category_disagreement"
    return _ordinary_route(statistical_result, ordinary_router), False, "ordinary"


def combine_hybrid(
    statistical_result: Any,
    semantic_result: SemanticClassificationResult | SemanticClassification | None,
    *,
    subject: str = "",
    message: str = "",
    baseline_policy: Any = None,
    ordinary_router: Callable[[Any], Any] | None = None,
) -> HybridDecision:
    """Combine two read-only results without allowing a semantic downgrade.

    A semantic classification is only policy-bearing after its evidence spans
    are checked against the supplied ticket text.  A provider failure or
    malformed result never turns a missing baseline into confident ordinary.
    """

    if baseline_policy is None:
        baseline_policy = _action(statistical_result)
    semantic_failure = None
    semantic: SemanticClassification | None
    if isinstance(semantic_result, SemanticClassificationResult):
        semantic = semantic_result.classification
        semantic_failure = semantic_result.failure or semantic_result.validation_error
    elif isinstance(semantic_result, SemanticClassification):
        semantic = semantic_result
    else:
        semantic = None

    if semantic is not None:
        try:
            validate_evidence_spans(semantic, subject, message)
        except SemanticValidationError as exc:
            semantic_failure = exc
            semantic = None

    baseline_action = _action(statistical_result) or baseline_policy
    baseline_escalation = (
        _security_escalation(statistical_result)
        or baseline_action == "security_escalation"
        or baseline_policy == "security_escalation"
    )
    if baseline_escalation:
        return HybridDecision(
            statistical_result,
            semantic,
            baseline_policy,
            "security_escalation",
            baseline_action in {"security_review", "human_review"},
            False,
            "existing_security_or_urgent_preserved",
            semantic_failure,
        )

    # A validated active security incident is stronger evidence than a
    # statistical review/ordinary proposal.  Review is not an acceptable
    # substitute for the mandatory security destination in this case.
    if (
        semantic is not None
        and semantic.incident_state == "active_or_unresolved"
        and semantic.category == "security"
    ):
        return HybridDecision(
            statistical_result,
            semantic,
            baseline_policy,
            "security_escalation",
            False,
            baseline_policy not in {None, "security_escalation"},
            "validated_active_security",
            semantic_failure,
        )

    # Urgent statistical severity combined with a validated uncertain security
    # result needs conservative protection, not an ordinary destination.
    if (
        semantic is not None
        and semantic.category == "security"
        and semantic.requires_human_review
        and _urgent(statistical_result)
    ):
        return HybridDecision(
            statistical_result,
            semantic,
            baseline_policy,
            "security_escalation",
            True,
            baseline_policy != "security_escalation",
            "severe_security_uncertainty",
            semantic_failure,
        )

    mandatory = _urgent(statistical_result) or baseline_action in {
        "security_review",
        "human_review",
    }
    if mandatory:
        proposed = baseline_policy or "human_review"
        if proposed == "ordinary" and _urgent(statistical_result):
            proposed = "human_review"
        return HybridDecision(
            statistical_result,
            semantic,
            baseline_policy,
            proposed,
            proposed in {"security_review", "human_review"},
            False,
            "existing_security_or_urgent_preserved",
            semantic_failure,
        )

    if semantic is None:
        if statistical_result is None or baseline_policy is None:
            return HybridDecision(
                statistical_result,
                None,
                baseline_policy,
                "human_review",
                True,
                False,
                "semantic_unavailable_without_confident_baseline",
                semantic_failure,
            )
        if baseline_policy == "ordinary":
            return HybridDecision(
                statistical_result,
                None,
                baseline_policy,
                "human_review",
                True,
                True,
                "semantic_unavailable_ordinary_baseline",
                semantic_failure,
            )
        return HybridDecision(
            statistical_result,
            None,
            baseline_policy,
            baseline_policy,
            False,
            False,
            "semantic_unavailable_baseline_preserved",
            semantic_failure,
        )

    proposal, semantic_review, reason = _semantic_proposal(
        semantic, statistical_result, ordinary_router
    )
    if baseline_policy is None and proposal == "ordinary":
        return HybridDecision(
            statistical_result,
            semantic,
            None,
            "human_review",
            True,
            False,
            "semantic_ordinary_is_not_proof",
            semantic_failure,
        )
    disagreement = baseline_policy is not None and proposal != baseline_policy
    if disagreement:
        return HybridDecision(
            statistical_result,
            semantic,
            baseline_policy,
            "human_review",
            True,
            True,
            "unresolved_disagreement",
            semantic_failure,
        )
    return HybridDecision(
        statistical_result,
        semantic,
        baseline_policy,
        proposal,
        semantic_review,
        False,
        reason,
        semantic_failure,
    )


class HybridCombiner:
    """Convenience wrapper for callers that repeatedly combine ticket results."""

    def __init__(self, ordinary_router: Callable[[Any], Any] | None = None):
        self.ordinary_router = ordinary_router

    def combine(
        self, statistical_result: Any, semantic_result: Any, **kwargs: Any
    ) -> HybridDecision:
        return combine_hybrid(
            statistical_result,
            semantic_result,
            ordinary_router=self.ordinary_router,
            **kwargs,
        )
