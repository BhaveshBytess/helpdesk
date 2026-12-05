from __future__ import annotations

from types import SimpleNamespace

from src.helpdesk.classification.confidence import ConfidencePolicy


def prediction(language="en", form="english", script="latin", ls=0.9, cs=0.8, us=0.8):
    return SimpleNamespace(
        language=language,
        language_form=form,
        script=script,
        language_confidence=ls,
        category="account",
        category_confidence=cs,
        urgency="normal",
        urgency_confidence=us,
    )


def test_supported_high_score_input_is_eligible() -> None:
    result = ConfidencePolicy().evaluate("Password reset", "I forgot it.", prediction())
    assert result.eligible is True
    assert result.reason_code == "ordinary_automation"


def test_empty_numeric_punctuation_and_unsupported_inputs_abstain() -> None:
    policy = ConfidencePolicy()
    for subject, body in [
        ("", ""),
        ("12345", "987"),
        ("!!!", "??"),
        ("Καλημέρα", "χρειάζομαι βοήθεια"),
    ]:
        result = policy.evaluate(subject, body, prediction())
        assert result.eligible is False
        assert result.reason_code in {
            "empty_input",
            "numeric_only",
            "punctuation_only",
            "unsupported_script",
        }


def test_mixed_native_script_is_explicitly_ambiguous() -> None:
    result = ConfidencePolicy().evaluate(
        "मदद চাই", "Hindi and Bangla text", prediction(script="mixed", form="hindi")
    )
    assert result.eligible is False
    assert result.reason_code == "contradictory_script"


def test_dimension_thresholds_are_conservative_and_boundary_is_eligible() -> None:
    policy = ConfidencePolicy()
    assert policy.thresholds == {"language": 0.45, "category": 0.26, "urgency": 0.80}

    at_boundary = policy.evaluate(
        "Password reset",
        "I forgot it.",
        prediction(ls=0.60, cs=0.30, us=0.80),
    )
    below_boundary = policy.evaluate(
        "Password reset",
        "I forgot it.",
        prediction(ls=0.60, cs=0.30, us=0.7999),
    )

    assert at_boundary.eligible is True
    assert below_boundary.eligible is False
    assert below_boundary.reason_code == "urgency_routing_uncertain"


def test_uncertain_urgency_can_be_reviewed_when_destination_is_independent() -> None:
    result = ConfidencePolicy().evaluate(
        "Password reset",
        "I forgot it.",
        prediction(ls=0.60, cs=0.30, us=0.7999),
        urgency_required=False,
    )
    assert result.eligible is True
    assert result.reason_code == "urgency_requires_review"
    assert result.flags["urgency_review_required"] is True
