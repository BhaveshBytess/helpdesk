import pytest

from helpdesk.semantic.classifier import (
    SemanticClassification,
    SemanticClassificationResult,
    SemanticFailure,
)
from helpdesk.semantic.hybrid import combine_hybrid


def semantic(**changes):
    values = dict(
        language="en",
        language_form="english",
        category="security",
        urgency="urgent",
        incident_state="active_or_unresolved",
        impact_level="high",
        containment_state="none",
        evidence_spans=("active now",),
        requires_human_review=False,
    )
    values.update(changes)
    return SemanticClassification(**values)


def test_existing_security_cannot_be_downgraded():
    decision = combine_hybrid(
        {
            "urgency": "urgent",
            "security_escalation": True,
            "action": "security_escalation",
        },
        semantic(category="account", urgency="normal", incident_state="ordinary"),
        subject="",
        message="active now",
        baseline_policy="security_escalation",
    )
    assert decision.proposed_policy == "security_escalation"
    assert decision.reason == "existing_security_or_urgent_preserved"


def test_validated_active_security_can_propose_escalation():
    result = SemanticClassificationResult(semantic(), "provider", "model", 1.0)
    decision = combine_hybrid(
        {"urgency": "normal", "action": "ordinary"},
        result,
        subject="active now",
        message="",
        baseline_policy="ordinary",
    )
    assert decision.proposed_policy == "security_escalation"
    assert decision.disagreement is True
    assert decision.review_required is False


def test_urgent_uncertain_security_cannot_fall_back_to_ordinary():
    result = SemanticClassificationResult(
        semantic(
            incident_state="unclear",
            impact_level="unclear",
            containment_state="unclear",
            urgency="normal",
            requires_human_review=True,
        ),
        "provider",
        "model",
        1.0,
    )
    decision = combine_hybrid(
        {
            "action": "ordinary",
            "category": "security",
            "urgency": "urgent",
        },
        result,
        subject="active now",
        baseline_policy="ordinary",
    )
    assert decision.proposed_policy == "security_escalation"
    assert decision.review_required is True


def test_validated_active_security_overrides_baseline_review():
    result = SemanticClassificationResult(semantic(), "provider", "model", 1.0)

    decision = combine_hybrid(
        {"action": "security_review", "urgency": "normal"},
        result,
        subject="active now",
        baseline_policy="security_review",
    )

    assert decision.proposed_policy == "security_escalation"
    assert decision.review_required is False
    assert decision.disagreement is True


def test_evidence_is_required_for_semantic_policy():
    result = SemanticClassificationResult(semantic(), "provider", "model", 1.0)
    decision = combine_hybrid(
        {"urgency": "normal", "action": "ordinary"},
        result,
        subject="not present",
        message="",
        baseline_policy="ordinary",
    )
    assert decision.semantic_result is None
    assert decision.proposed_policy == "human_review"
    assert decision.review_required and decision.disagreement
    assert decision.semantic_failure.code == "invalid_evidence"


def test_unresolved_disagreement_requires_review():
    result = SemanticClassificationResult(
        semantic(urgency="normal", incident_state="ordinary"),
        "provider",
        "model",
        1.0,
    )
    decision = combine_hybrid(
        {"action": "ordinary"}, result, subject="active now", baseline_policy="ordinary"
    )
    assert decision.review_required is False

    result = SemanticClassificationResult(
        semantic(
            incident_state="suspected", urgency="high", requires_human_review=True
        ),
        "provider",
        "model",
        1.0,
    )
    decision = combine_hybrid(
        {"action": "ordinary"}, result, subject="active now", baseline_policy="ordinary"
    )
    assert decision.proposed_policy == "human_review"
    assert decision.review_required and decision.disagreement


def test_provider_failure_with_ordinary_baseline_requires_review():
    result = SemanticClassificationResult(
        None,
        "provider",
        "model",
        1.0,
        failure=SemanticFailure("timeout", "timed out", True),
    )
    decision = combine_hybrid(
        {"action": "ordinary"}, result, baseline_policy="ordinary"
    )
    assert decision.proposed_policy == "human_review"
    assert decision.review_required and decision.disagreement


@pytest.mark.parametrize(
    "baseline", ["security_escalation", "security_review", "human_review"]
)
def test_provider_failure_preserves_mandatory_baseline(baseline):
    result = SemanticClassificationResult(
        None,
        "provider",
        "model",
        1.0,
        failure=SemanticFailure("timeout", "timed out", True),
    )
    decision = combine_hybrid({"action": baseline}, result, baseline_policy=baseline)
    assert decision.proposed_policy == baseline
    assert decision.review_required is (baseline != "security_escalation")
    assert decision.disagreement is False


def test_semantic_ordinary_without_baseline_is_not_confident():
    result = SemanticClassificationResult(
        semantic(
            category="account",
            urgency="normal",
            incident_state="ordinary",
            evidence_spans=("ordinary request",),
        ),
        "provider",
        "model",
        1.0,
    )
    decision = combine_hybrid(None, result, subject="ordinary request")
    assert decision.proposed_policy == "human_review"
    assert decision.reason == "semantic_ordinary_is_not_proof"
