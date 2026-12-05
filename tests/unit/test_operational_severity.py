from __future__ import annotations

from src.helpdesk.classification.service import RawClassification
from src.helpdesk.classification.severity import assess_severity


def prediction(
    *,
    urgency: str = "normal",
    urgency_confidence: float = 0.7,
    urgency_scores: tuple[tuple[str, float], ...] = (
        ("low", 0.1),
        ("normal", 0.7),
        ("high", 0.15),
        ("urgent", 0.05),
    ),
) -> RawClassification:
    return RawClassification(
        language="en",
        language_form="english",
        script="latin",
        category="technical",
        urgency=urgency,
        language_confidence=0.95,
        category_confidence=0.95,
        urgency_confidence=urgency_confidence,
        model_version="test-model",
        urgency_scores=urgency_scores,
    )


def test_severe_group_evidence_requires_provisional_urgent_review() -> None:
    result = assess_severity(
        prediction(
            urgency="normal",
            urgency_confidence=0.84,
            urgency_scores=(
                ("low", 0.05),
                ("normal", 0.84),
                ("high", 0.08),
                ("urgent", 0.03),
            ),
        ),
        automatic=True,
        destination_is_triage=False,
    )

    assert result.review_required is True
    assert result.operational_priority == "urgent"
    assert result.provisional is True


def test_low_severity_without_severe_group_evidence_stays_ordinary() -> None:
    result = assess_severity(
        prediction(
            urgency="normal",
            urgency_confidence=0.84,
            urgency_scores=(
                ("low", 0.05),
                ("normal", 0.84),
                ("high", 0.04),
                ("urgent", 0.02),
            ),
        ),
        automatic=True,
        destination_is_triage=False,
    )

    assert result.review_required is False
    assert result.operational_priority == "normal"
    assert result.provisional is False


def test_uncertain_high_or_urgent_keeps_conservative_priority_and_review() -> None:
    for urgency, priority in (("high", "high"), ("urgent", "urgent")):
        result = assess_severity(
            prediction(
                urgency=urgency,
                urgency_confidence=0.7,
                urgency_scores=(
                    ("low", 0.05),
                    ("normal", 0.1),
                    ("high", 0.7 if urgency == "high" else 0.1),
                    ("urgent", 0.7 if urgency == "urgent" else 0.15),
                ),
            ),
            automatic=True,
            destination_is_triage=False,
        )

        assert result.review_required is True
        assert result.operational_priority == priority
        assert result.provisional is True


def test_triage_does_not_gain_a_second_severity_review_requirement() -> None:
    result = assess_severity(
        prediction(urgency="normal"),
        automatic=False,
        destination_is_triage=True,
    )

    assert result.review_required is False
    assert result.operational_priority == "normal"
    assert result.provisional is False


def test_security_escalation_remains_urgent_and_not_provisional() -> None:
    result = assess_severity(
        prediction(urgency="normal"),
        automatic=False,
        destination_is_triage=False,
        security_escalation=True,
    )

    assert result.review_required is False
    assert result.operational_priority == "urgent"
    assert result.provisional is False


def test_security_review_requires_a_pending_operational_review() -> None:
    result = assess_severity(
        prediction(urgency="normal"),
        automatic=True,
        destination_is_triage=True,
        security_review_required=True,
    )

    assert result.review_required is True
    assert result.operational_priority == "high"
    assert result.provisional is True
