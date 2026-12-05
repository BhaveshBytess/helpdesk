from __future__ import annotations

import pytest

from src.helpdesk.classification.urgency import (
    LinearUrgencyClassifier,
    MajorityUrgencyClassifier,
    SecurityUrgencyOverride,
    evaluate_development,
)


def record(subject: str, body: str, urgency: str) -> dict[str, str]:
    return {"subject": subject, "body": body, "urgency": urgency}


def test_majority_baseline_is_bounded_and_deterministic() -> None:
    classifier = MajorityUrgencyClassifier(max_training_records=3)
    with pytest.raises(RuntimeError, match="fitted"):
        classifier.predict("ignored", "ignored")

    classifier.fit(
        [
            record("Question", "Can you explain this?", "normal"),
            record("Small issue", "It is inconvenient.", "normal"),
            record("Notice", "No rush.", "low"),
        ]
    )

    prediction = classifier.predict("ignored", "ignored")

    assert prediction.urgency == "normal"
    assert prediction.urgency_confidence == pytest.approx(2 / 3)
    assert prediction.model_version
    with pytest.raises(ValueError, match="bound"):
        MajorityUrgencyClassifier(max_training_records=1).fit(
            [record("a", "b", "low"), record("c", "d", "low")]
        )


def test_linear_candidate_uses_only_subject_and_body_and_returns_contract() -> None:
    classifier = LinearUrgencyClassifier().fit(
        [
            record("Routine question", "Please tell me where settings are.", "low"),
            record("Service is down", "Nobody can log in right now.", "high"),
            record("Account hacked", "My account was taken over.", "urgent"),
            record("How do I reset", "I forgot my password.", "normal"),
        ]
    )

    prediction = classifier.predict("Account hacked", "My account was taken over.")

    assert prediction.urgency in {"low", "normal", "high", "urgent"}
    assert 0 <= prediction.urgency_confidence <= 1
    assert prediction.model_version == "urgency-linear-logreg-balanced-v1"


def test_development_evaluation_exposes_urgent_recall_and_confusion_matrix() -> None:
    classifier = MajorityUrgencyClassifier().fit(
        [record("one", "one", "normal"), record("two", "two", "urgent")]
    )
    result = evaluate_development(
        classifier,
        [
            record("a", "a", "urgent"),
            record("b", "b", "normal"),
            record("c", "c", "low"),
        ],
    )

    assert result.macro_f1 == pytest.approx(1 / 8)
    assert result.per_class["urgent"]["recall"] == 0
    assert result.confusion_matrix[3][1] == 1
    assert len(result.confusion_matrix) == 4


def test_security_override_is_separate_from_classifier() -> None:
    policy = SecurityUrgencyOverride()

    assert policy.applies("Account hacked", "Someone took over my account.")
    assert not policy.applies("Urgent question", "Please explain the password reset.")
