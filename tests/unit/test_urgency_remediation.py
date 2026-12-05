from __future__ import annotations

import pytest

from src.helpdesk.classification.urgency import (
    RemediatedUrgencyClassifier,
    evaluate_development,
    load_frozen_train_development,
)


def test_remediated_candidate_is_word_only_and_returns_raw_score() -> None:
    classifier = RemediatedUrgencyClassifier().fit(
        [
            {"subject": "routine", "body": "question", "urgency": "low"},
            {"subject": "please help", "body": "normal request", "urgency": "normal"},
            {"subject": "service down", "body": "team blocked", "urgency": "high"},
            {
                "subject": "account hacked",
                "body": "takeover active",
                "urgency": "urgent",
            },
        ]
    )
    prediction = classifier.predict("service down", "team blocked")
    assert prediction.model_version == "urgency-linear-logreg-word-balanced-v1"
    assert prediction.urgency in {"low", "normal", "high", "urgent"}
    assert 0 <= prediction.urgency_confidence <= 1


def test_development_evaluation_keeps_raw_predictions_separate() -> None:
    classifier = RemediatedUrgencyClassifier().fit(
        [
            {"subject": "routine", "body": "question", "urgency": "normal"},
            {"subject": "urgent", "body": "active", "urgency": "urgent"},
        ]
    )
    result = evaluate_development(
        classifier,
        [{"subject": "urgent", "body": "active", "urgency": "urgent"}],
    )
    assert result.raw_predictions[0].urgency_confidence > 0


def test_selected_candidate_reproduces_development_safety_metrics() -> None:
    train, development = load_frozen_train_development()
    result = evaluate_development(
        RemediatedUrgencyClassifier().fit(train),
        development,
    )

    assert result.macro_f1 == pytest.approx(0.4555, abs=0.0001)
    assert result.per_class["urgent"]["precision"] == pytest.approx(0.6)
    assert result.per_class["urgent"]["recall"] == pytest.approx(0.3)
    # Rows are actual labels and columns are predictions.  This confirms that
    # urgent cases are not silently remapped into a severity grouping.
    assert result.confusion_matrix[3] == (0, 1, 6, 3)
