"""Operational severity protection kept separate from urgency classification."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .confidence import ConfidencePolicy

SEVERE_SCORE_FLOOR = 0.05
URGENCY_REVIEW_THRESHOLD = ConfidencePolicy.thresholds["urgency"]
OPERATIONAL_PRIORITIES = ("low", "normal", "high", "urgent")


@dataclass(frozen=True)
class SeverityDecision:
    operational_priority: str
    provisional: bool
    review_required: bool
    reason_code: str


def _score_vector(prediction: Any) -> dict[str, float]:
    return {
        str(label): float(score)
        for label, score in getattr(prediction, "urgency_scores", ())
    }


def assess_severity(
    prediction: Any | None,
    *,
    automatic: bool,
    destination_is_triage: bool,
    security_escalation: bool = False,
    security_review_required: bool = False,
) -> SeverityDecision:
    """Add operational protection without changing statistical urgency.

    The severe score floor is an operational evidence screen, not a calibrated
    probability and not a classifier confidence threshold. It is used only
    after a reliable ordinary destination has been selected. Tickets already
    sent to triage already have a human-review protection, while confirmed
    security incidents retain their separate urgent precedence.
    """

    if security_escalation:
        return SeverityDecision("urgent", False, False, "confirmed_security_priority")
    if security_review_required:
        return SeverityDecision("high", True, True, "security_review_priority")
    if prediction is None:
        return SeverityDecision("normal", False, False, "no_prediction")

    urgency = str(getattr(prediction, "urgency", "normal"))
    if urgency not in OPERATIONAL_PRIORITIES:
        urgency = "normal"
    if not automatic or destination_is_triage:
        return SeverityDecision(urgency, False, False, "existing_review_boundary")

    confidence = float(getattr(prediction, "urgency_confidence", 0.0))
    scores = _score_vector(prediction)
    if urgency in {"low", "normal"}:
        severe_score = max(scores.get("high", 0.0), scores.get("urgent", 0.0))
        severe_risk = not scores or severe_score >= SEVERE_SCORE_FLOOR
        if severe_risk:
            return SeverityDecision(
                "urgent",
                True,
                True,
                "severe_risk_requires_expedited_review",
            )
    elif confidence < URGENCY_REVIEW_THRESHOLD:
        return SeverityDecision(
            urgency,
            True,
            True,
            "uncertain_severity_requires_review",
        )

    return SeverityDecision(urgency, False, False, "operational_priority_matches_raw")
