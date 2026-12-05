"""Category-only supervised classifiers for helpdesk tickets.

The classifiers in this module deliberately have a small boundary: inference
accepts only ``subject`` and ``body``.  Dataset metadata is useful for
development reporting, but is never a model feature.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import FeatureUnion, Pipeline

CATEGORIES = ("billing", "technical", "security", "account", "other")
Category = str


@dataclass(frozen=True)
class CategoryPrediction:
    category: Category
    category_confidence: float
    model_version: str

    def __post_init__(self) -> None:
        if self.category not in CATEGORIES:
            raise ValueError(f"invalid category: {self.category}")
        if not 0 <= self.category_confidence <= 1:
            raise ValueError("category_confidence must be in [0, 1]")
        if not self.model_version.strip():
            raise ValueError("model_version must be nonempty")


def _text(subject: str, body: str) -> str:
    return f"{subject}\n{body}"


def _training_data(
    records: Iterable[Mapping[str, str]],
) -> tuple[list[str], list[str]]:
    texts: list[str] = []
    labels: list[str] = []
    for record in records:
        texts.append(_text(record["subject"], record["body"]))
        labels.append(record["category"])
    if not texts:
        raise ValueError("at least one training record is required")
    unknown = set(labels) - set(CATEGORIES)
    if unknown:
        raise ValueError(f"unknown category labels: {sorted(unknown)}")
    return texts, labels


class MajorityCategoryClassifier:
    """Bounded majority baseline with deterministic tie-breaking."""

    model_version = "category-majority-v1"

    def __init__(self) -> None:
        self.category: str | None = None
        self.confidence = 0.0

    def fit(self, records: Iterable[Mapping[str, str]]) -> MajorityCategoryClassifier:
        _, labels = _training_data(records)
        counts = Counter(labels)
        self.category = min(
            CATEGORIES,
            key=lambda category: (-counts[category], CATEGORIES.index(category)),
        )
        self.confidence = counts[self.category] / len(labels)
        return self

    def predict(self, subject: str, body: str) -> CategoryPrediction:
        if self.category is None:
            raise RuntimeError("classifier has not been fitted")
        return CategoryPrediction(self.category, self.confidence, self.model_version)

    def predict_many(
        self, records: Iterable[Mapping[str, str]]
    ) -> list[CategoryPrediction]:
        return [self.predict(record["subject"], record["body"]) for record in records]


class _VectorCategoryClassifier:
    """Shared inference contract for fitted scikit-learn category models."""

    model_version: str

    def __init__(self, estimator: Pipeline) -> None:
        self.estimator = estimator

    def fit(self, records: Iterable[Mapping[str, str]]) -> _VectorCategoryClassifier:
        texts, labels = _training_data(records)
        self.estimator.fit(texts, labels)
        return self

    def predict(self, subject: str, body: str) -> CategoryPrediction:
        probabilities = self.estimator.predict_proba([_text(subject, body)])[0]
        classes = self.estimator.classes_
        index = int(probabilities.argmax())
        return CategoryPrediction(
            str(classes[index]), float(probabilities[index]), self.model_version
        )

    def predict_many(
        self, records: Iterable[Mapping[str, str]]
    ) -> list[CategoryPrediction]:
        return [self.predict(record["subject"], record["body"]) for record in records]


class CharacterNgramCategoryClassifier(_VectorCategoryClassifier):
    """Character TF-IDF n-grams followed by multinomial logistic regression."""

    model_version = "category-char-tfidf-logreg-v1"

    def __init__(self) -> None:
        super().__init__(
            Pipeline(
                [
                    (
                        "features",
                        TfidfVectorizer(
                            analyzer="char",
                            ngram_range=(3, 5),
                            lowercase=True,
                            sublinear_tf=True,
                        ),
                    ),
                    (
                        "classifier",
                        LogisticRegression(
                            max_iter=1000,
                            solver="lbfgs",
                            random_state=20261201,
                        ),
                    ),
                ]
            )
        )


class CombinedNgramCategoryClassifier(_VectorCategoryClassifier):
    """Character plus word TF-IDF candidate for development comparison."""

    model_version = "category-char-word-tfidf-logreg-v1"

    def __init__(self) -> None:
        super().__init__(
            Pipeline(
                [
                    (
                        "features",
                        FeatureUnion(
                            [
                                (
                                    "character",
                                    TfidfVectorizer(
                                        analyzer="char",
                                        ngram_range=(3, 5),
                                        lowercase=True,
                                        sublinear_tf=True,
                                    ),
                                ),
                                (
                                    "word",
                                    TfidfVectorizer(
                                        analyzer="word",
                                        ngram_range=(1, 2),
                                        lowercase=True,
                                        sublinear_tf=True,
                                    ),
                                ),
                            ]
                        ),
                    ),
                    (
                        "classifier",
                        LogisticRegression(
                            max_iter=1000,
                            solver="lbfgs",
                            random_state=20261201,
                        ),
                    ),
                ]
            )
        )


def evaluate_predictions(
    predictions: Sequence[CategoryPrediction],
    records: Sequence[Mapping[str, str]],
) -> dict[str, object]:
    """Return accuracy and a row-major confusion matrix for development use."""
    if len(predictions) != len(records):
        raise ValueError("predictions and records must have equal length")
    matrix = {
        actual: {predicted: 0 for predicted in CATEGORIES} for actual in CATEGORIES
    }
    correct = 0
    for prediction, record in zip(predictions, records):
        actual = record["category"]
        predicted = prediction.category
        matrix[actual][predicted] += 1
        correct += actual == predicted
    return {
        "count": len(records),
        "accuracy": correct / len(records) if records else 0.0,
        "confusion_matrix": matrix,
    }
