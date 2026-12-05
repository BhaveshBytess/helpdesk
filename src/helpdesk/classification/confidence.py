"""Development-derived confidence gating without calibration claims."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .script import observe_script


@dataclass(frozen=True)
class ConfidenceDecision:
    eligible: bool
    reason_code: str
    thresholds: dict[str, float]
    flags: dict[str, bool]


class ConfidencePolicy:
    """Decision-aware confidence gate selected from development data.

    Language and category scores are required for ordinary destination
    assignment.  Urgency is required when active routing rules inspect it;
    otherwise a low urgency score is retained as review evidence without
    blocking a destination whose routing is urgency-independent.
    """

    thresholds = {"language": 0.45, "category": 0.26, "urgency": 0.80}
    model_version = "confidence-policy-development-v1"

    def evaluate(
        self,
        subject: str,
        body: str,
        prediction: Any,
        *,
        urgency_required: bool = True,
    ) -> ConfidenceDecision:
        text = f"{subject}\n{body}"
        if not text.strip():
            return self._abstain("empty_input")
        if not any(char.isalpha() for char in text):
            if any(char.isdigit() for char in text):
                return self._abstain("numeric_only")
            return self._abstain("punctuation_only")
        observation = observe_script(subject, body)
        if (
            observation.script in {"unknown", "unsupported"}
            or observation.unsupported_letters
        ):
            return self._abstain("unsupported_script")
        if (
            observation.script == "mixed"
            and observation.devanagari_letters
            and observation.bengali_letters
        ):
            return self._abstain("contradictory_script")
        scores = {
            "language": float(prediction.language_confidence),
            "category": float(prediction.category_confidence),
            "urgency": float(prediction.urgency_confidence),
        }
        below = [
            dimension
            for dimension, threshold in self.thresholds.items()
            if dimension != "urgency" and scores[dimension] < threshold
        ]
        urgency_below = scores["urgency"] < self.thresholds["urgency"]
        if below:
            result = self._abstain("confidence_below_threshold")
            result.flags["low_score_dimensions"] = True
            return result
        if urgency_below and urgency_required:
            result = self._abstain("urgency_routing_uncertain")
            result.flags["low_score_dimensions"] = True
            result.flags["urgency_review_required"] = True
            return result
        if urgency_below:
            return ConfidenceDecision(
                True,
                "urgency_requires_review",
                dict(self.thresholds),
                {
                    "supported_script": True,
                    "ambiguous_script": False,
                    "urgency_review_required": True,
                },
            )
        return ConfidenceDecision(
            True,
            "ordinary_automation",
            dict(self.thresholds),
            {
                "supported_script": True,
                "ambiguous_script": False,
                "urgency_review_required": False,
            },
        )

    def _abstain(self, reason: str) -> ConfidenceDecision:
        return ConfidenceDecision(
            False,
            reason,
            dict(self.thresholds),
            {
                "supported_script": False,
                "ambiguous_script": reason == "contradictory_script",
            },
        )


evaluate_confidence = ConfidencePolicy().evaluate
