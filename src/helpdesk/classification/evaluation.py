"""Frozen-corpus loading and label-independent evaluation primitives."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from sklearn.metrics import confusion_matrix, f1_score, precision_recall_fscore_support

EXPECTED_CORPUS_SHA256 = (
    "814c8e511f7b6c56c8f0357dec3155849c42cbcd67ee6b0fc7e0e7c20234de65"
)
EXPECTED_MANIFEST_SHA256 = (
    "86120c7ebe6ebd61df8172044ff347ccb05b3aa5f1374da3e48a7e6b064cecbf"
)
SPLITS = ("train", "development", "test")


@dataclass(frozen=True)
class FrozenCorpus:
    train: tuple[dict[str, object], ...]
    development: tuple[dict[str, object], ...]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_frozen_corpus(
    corpus_path: Path | str = Path("data/tickets.jsonl"),
    manifest_path: Path | str = Path("data/splits.json"),
) -> FrozenCorpus:
    """Load the frozen corpus after checking bytes, IDs, and split integrity."""
    corpus_path, manifest_path = Path(corpus_path), Path(manifest_path)
    if _sha256(corpus_path) != EXPECTED_CORPUS_SHA256:
        raise ValueError("corpus checksum does not match the frozen manifest")
    if _sha256(manifest_path) != EXPECTED_MANIFEST_SHA256:
        raise ValueError("split manifest checksum does not match the frozen manifest")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("corpus_sha256") != EXPECTED_CORPUS_SHA256:
        raise ValueError("manifest records a different corpus checksum")
    manifest_ids = {
        ticket_id for name in SPLITS for ticket_id in manifest.get(name, [])
    }
    corpus_ids: set[str] = set()
    by_id: dict[str, dict[str, object]] = {}
    train_ids = set(manifest.get("train", []))
    development_ids = set(manifest.get("development", []))
    for line in corpus_path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        ticket_id = str(record["id"])
        if ticket_id in corpus_ids:
            raise ValueError("corpus contains duplicate IDs")
        corpus_ids.add(ticket_id)
        if ticket_id in train_ids or ticket_id in development_ids:
            by_id[ticket_id] = record
    if len(corpus_ids) != 600:
        raise ValueError("frozen corpus must contain 600 records")
    if corpus_ids != manifest_ids:
        raise ValueError("manifest IDs do not match the corpus")
    if len(by_id) != len(train_ids) + len(development_ids):
        raise ValueError("train or development IDs are missing from the corpus")
    assigned: list[str] = []
    parts: dict[str, tuple[dict[str, object], ...]] = {}
    for name in SPLITS:
        ids = manifest.get(name)
        if (
            not isinstance(ids, list)
            or len(ids) != {"train": 360, "development": 120, "test": 120}[name]
        ):
            raise ValueError(f"invalid {name} split in manifest")
        if any(ticket_id not in corpus_ids for ticket_id in ids):
            raise ValueError(f"{name} references an unknown ticket")
        if name != "test":
            parts[name] = tuple(by_id[ticket_id] for ticket_id in ids)
        assigned.extend(ids)
    if len(assigned) != len(set(assigned)) or set(assigned) != corpus_ids:
        raise ValueError("manifest splits are not a complete partition")
    # The held-out records are deliberately not returned. Their IDs are
    # checked for manifest integrity, but their labels cannot enter selection.
    return FrozenCorpus(parts["train"], parts["development"])


def load_frozen_train_development(
    corpus_path: Path | str = Path("data/tickets.jsonl"),
    manifest_path: Path | str = Path("data/splits.json"),
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Return only train and development records from the frozen manifest."""
    frozen = load_frozen_corpus(corpus_path, manifest_path)
    return list(frozen.train), list(frozen.development)


def _counts(
    y_true: Sequence[str], y_pred: Sequence[str], labels: Sequence[str]
) -> dict[str, dict[str, int | float | None]]:
    precision, recall, f1, support = precision_recall_fscore_support(
        y_true, y_pred, labels=list(labels), zero_division=0
    )
    result = {}
    for label, p, r, score, n in zip(labels, precision, recall, f1, support):
        result[label] = {
            "precision": float(p) if n else None,
            "recall": float(r) if n else None,
            "f1": float(score) if n else None,
            "support": int(n),
        }
    return result


def evaluate_predictions(
    y_true: Iterable[str], y_pred: Iterable[str], labels: Sequence[str]
) -> dict[str, object]:
    """Return metrics with explicit support counts and honest zero support."""
    truth, predictions = list(y_true), list(y_pred)
    if len(truth) != len(predictions):
        raise ValueError("truth and prediction lengths differ")
    cm = confusion_matrix(truth, predictions, labels=list(labels))
    supports = Counter(truth)
    return {
        "sample_count": len(truth),
        "accuracy": sum(a == b for a, b in zip(truth, predictions)) / len(truth)
        if truth
        else 0.0,
        "macro_f1": float(
            f1_score(
                truth,
                predictions,
                labels=list(labels),
                average="macro",
                zero_division=0,
            )
        )
        if truth
        else 0.0,
        "per_class": _counts(truth, predictions, labels),
        "confusion_matrix": {"labels": list(labels), "counts": cm.tolist()},
        "support": {label: int(supports.get(label, 0)) for label in labels},
    }


def majority_baseline(
    y_train: Iterable[str], y_evaluation: Iterable[str], labels: Sequence[str]
) -> dict[str, object]:
    """Evaluate the train-majority label against an evaluation set."""
    train = list(y_train)
    majority = Counter(train).most_common(1)[0][0] if train else labels[0]
    truth = list(y_evaluation)
    return {
        "majority_label": majority,
        **evaluate_predictions(truth, [majority] * len(truth), labels),
    }


def evaluate_language_candidates(
    train: Sequence[dict[str, object]],
    development: Sequence[dict[str, object]],
) -> dict[str, dict[str, object]]:
    """Compare the required language candidates using development only."""
    from .language import (
        HybridLanguageClassifier,
        LanguageClassifier,
        MajorityLanguageClassifier,
    )

    truth = [str(row["language"]) for row in development]
    candidates = {
        "majority": MajorityLanguageClassifier().fit(train),
        "char_tfidf_logreg": LanguageClassifier("char").fit(train),
        "char_word_tfidf_logreg": LanguageClassifier("char_word").fit(train),
        "hybrid_native_plus_latin": HybridLanguageClassifier().fit(train),
    }
    results: dict[str, dict[str, object]] = {}
    for name, classifier in candidates.items():
        predictions = [
            classifier.predict(str(row["subject"]), str(row["body"])).language
            for row in development
        ]
        result = evaluate_predictions(truth, predictions, ("en", "hi", "bn"))
        for field, group_key in (
            ("per_language", "language"),
            ("per_language_form", "language_form"),
        ):
            grouped: dict[str, dict[str, object]] = {}
            for value in sorted({str(row[group_key]) for row in development}):
                indexes = [
                    i
                    for i, row in enumerate(development)
                    if str(row[group_key]) == value
                ]
                grouped[value] = evaluate_predictions(
                    [truth[i] for i in indexes],
                    [predictions[i] for i in indexes],
                    ("en", "hi", "bn"),
                )
            result[field] = grouped
        result["model_version"] = classifier.model_version
        result["development_errors"] = [
            {
                "id": str(row["id"]),
                "actual": truth[index],
                "predicted": predictions[index],
            }
            for index, row in enumerate(development)
            if truth[index] != predictions[index]
        ]
        results[name] = result
    return results
