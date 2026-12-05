"""Development-only urgency classifier candidates.

The classifiers in this module are deliberately not wired into the
application.  They consume only the subject and body text of a ticket.  The
frozen split loader never materializes the held-out test records, which makes
it suitable for candidate comparison and error analysis without test-label
contamination.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Protocol, Sequence

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import FeatureUnion, Pipeline
from sklearn.preprocessing import StandardScaler

URGENCY_LABELS = ("low", "normal", "high", "urgent")
_COMPROMISE_TERMS = re.compile(
    r"\b(?:hacked|ransomware|malware|unauthori[sz]ed access|account takeover)\b",
    re.IGNORECASE,
)


class TicketRecord(Protocol):
    subject: str
    body: str
    urgency: str


def _text(record: Mapping[str, object] | TicketRecord) -> str:
    """Create the sole model input from the contract's two text fields."""

    if isinstance(record, Mapping):
        return f"{record['subject']} {record['body']}"
    return f"{record.subject} {record.body}"


def _label(record: Mapping[str, object] | TicketRecord) -> str:
    if isinstance(record, Mapping):
        return str(record["urgency"])
    return record.urgency


@dataclass(frozen=True)
class UrgencyPrediction:
    """The classifier-facing portion of the Day 2 classification contract."""

    urgency: str
    urgency_confidence: float
    model_version: str
    score_vector: tuple[tuple[str, float], ...] = ()

    def __post_init__(self) -> None:
        if self.urgency not in URGENCY_LABELS:
            raise ValueError(f"invalid urgency: {self.urgency}")
        if not 0 <= self.urgency_confidence <= 1:
            raise ValueError("urgency_confidence must be in [0, 1]")
        if not self.model_version.strip():
            raise ValueError("model_version must be nonempty")


class UrgencyClassifier(Protocol):
    model_version: str

    def fit(self, records: Iterable[Mapping[str, object]]) -> UrgencyClassifier: ...

    def predict(self, subject: str, body: str) -> UrgencyPrediction: ...


class MajorityUrgencyClassifier:
    """A bounded, deterministic majority-class baseline."""

    model_version = "urgency-majority-v1"

    def __init__(self, *, max_training_records: int = 10_000) -> None:
        if max_training_records < 1:
            raise ValueError("max_training_records must be positive")
        self.max_training_records = max_training_records
        self._label = "normal"
        self._confidence = 0.0
        self._fitted = False

    def fit(self, records: Iterable[Mapping[str, object]]) -> MajorityUrgencyClassifier:
        materialized = list(records)
        if len(materialized) > self.max_training_records:
            raise ValueError("training record bound exceeded")
        counts = Counter(_label(record) for record in materialized)
        unknown = set(counts) - set(URGENCY_LABELS)
        if unknown:
            raise ValueError(f"unknown urgency labels: {sorted(unknown)}")
        if not counts:
            raise ValueError("at least one training record is required")
        self._label = min(
            counts, key=lambda label: (-counts[label], URGENCY_LABELS.index(label))
        )
        self._confidence = counts[self._label] / len(materialized)
        self._fitted = True
        return self

    def predict(self, subject: str, body: str) -> UrgencyPrediction:
        del subject, body
        if not self._fitted:
            raise RuntimeError("classifier must be fitted before prediction")
        return UrgencyPrediction(self._label, self._confidence, self.model_version)


class LinearUrgencyClassifier:
    """A balanced linear text candidate using word and character n-grams."""

    model_version = "urgency-linear-logreg-balanced-v1"

    def __init__(self) -> None:
        features = FeatureUnion(
            [
                (
                    "word",
                    TfidfVectorizer(
                        lowercase=True,
                        ngram_range=(1, 2),
                        min_df=1,
                        sublinear_tf=True,
                    ),
                ),
                (
                    "char",
                    TfidfVectorizer(
                        analyzer="char_wb",
                        ngram_range=(3, 5),
                        min_df=1,
                        sublinear_tf=True,
                    ),
                ),
            ]
        )
        self._pipeline = Pipeline(
            [
                ("features", features),
                ("scale", StandardScaler(with_mean=False)),
                (
                    "classifier",
                    LogisticRegression(
                        class_weight="balanced",
                        max_iter=1_000,
                        random_state=20261201,
                    ),
                ),
            ]
        )
        self._fitted = False

    def fit(self, records: Iterable[Mapping[str, object]]) -> LinearUrgencyClassifier:
        materialized = list(records)
        if not materialized:
            raise ValueError("at least one training record is required")
        labels = [_label(record) for record in materialized]
        unknown = set(labels) - set(URGENCY_LABELS)
        if unknown:
            raise ValueError(f"unknown urgency labels: {sorted(unknown)}")
        self._pipeline.fit([_text(record) for record in materialized], labels)
        self._fitted = True
        return self

    def predict(self, subject: str, body: str) -> UrgencyPrediction:
        if not self._fitted:
            raise RuntimeError("classifier must be fitted before prediction")
        text = f"{subject} {body}"
        probabilities = self._pipeline.predict_proba([text])[0]
        classes = self._pipeline.named_steps["classifier"].classes_
        index = int(np.argmax(probabilities))
        return UrgencyPrediction(
            str(classes[index]),
            float(probabilities[index]),
            self.model_version,
            tuple(
                (str(label), float(score))
                for label, score in zip(classes, probabilities)
            ),
        )


class RemediatedUrgencyClassifier(LinearUrgencyClassifier):
    """Development-selected word-only balanced candidate.

    The selected configuration is intentionally separate from the historical
    baseline so old candidate evidence remains reproducible.  Its score is
    still a model score, not a calibrated probability.
    """

    model_version = "urgency-linear-logreg-word-balanced-v1"

    def __init__(self) -> None:
        self._pipeline = Pipeline(
            [
                (
                    "features",
                    TfidfVectorizer(
                        lowercase=True,
                        ngram_range=(1, 2),
                        min_df=1,
                        sublinear_tf=True,
                    ),
                ),
                ("scale", StandardScaler(with_mean=False)),
                (
                    "classifier",
                    LogisticRegression(
                        class_weight="balanced",
                        max_iter=1_000,
                        random_state=20261201,
                    ),
                ),
            ]
        )
        self._fitted = False


class SecurityUrgencyOverride:
    """A separate policy hook; it is not applied to model candidate results."""

    def applies(self, subject: str, body: str) -> bool:
        return bool(_COMPROMISE_TERMS.search(f"{subject} {body}"))


@dataclass(frozen=True)
class EvaluationResult:
    macro_f1: float
    per_class: dict[str, dict[str, float]]
    confusion_matrix: tuple[tuple[int, ...], ...]
    raw_predictions: tuple[UrgencyPrediction, ...] = ()
    labels: tuple[str, ...] = URGENCY_LABELS


def evaluate_development(
    classifier: UrgencyClassifier, records: Sequence[Mapping[str, object]]
) -> EvaluationResult:
    """Evaluate only the supplied development records."""

    from sklearn.metrics import confusion_matrix, precision_recall_fscore_support

    actual = [_label(record) for record in records]
    raw_predictions = tuple(
        classifier.predict(str(record["subject"]), str(record["body"]))
        for record in records
    )
    predicted = [prediction.urgency for prediction in raw_predictions]
    precision, recall, f1, _ = precision_recall_fscore_support(
        actual, predicted, labels=URGENCY_LABELS, zero_division=0
    )
    matrix = confusion_matrix(actual, predicted, labels=URGENCY_LABELS)
    return EvaluationResult(
        macro_f1=float(np.mean(f1)),
        per_class={
            label: {
                "precision": float(precision[index]),
                "recall": float(recall[index]),
                "f1": float(f1[index]),
            }
            for index, label in enumerate(URGENCY_LABELS)
        },
        confusion_matrix=tuple(tuple(int(value) for value in row) for row in matrix),
        raw_predictions=raw_predictions,
    )


def load_frozen_train_development(
    corpus_path: Path = Path("data/tickets.jsonl"),
    manifest_path: Path = Path("data/splits.json"),
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Load train/development IDs from the frozen manifest, excluding test IDs."""

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    train_ids = set(manifest["train"])
    development_ids = set(manifest["development"])
    if train_ids & development_ids:
        raise ValueError("frozen manifest overlaps train and development")
    records_by_id: dict[str, dict[str, object]] = {}
    for line in corpus_path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        record_id = str(record["id"])
        if record_id in train_ids or record_id in development_ids:
            records_by_id[record_id] = record
    if len(records_by_id) != len(train_ids) + len(development_ids):
        raise ValueError("frozen manifest references missing train/development records")
    train = [records_by_id[record_id] for record_id in manifest["train"]]
    development = [records_by_id[record_id] for record_id in manifest["development"]]
    return train, development
