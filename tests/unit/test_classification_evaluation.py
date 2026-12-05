import pytest

from helpdesk.classification.evaluation import (
    evaluate_predictions,
    load_frozen_train_development,
)


def test_frozen_loader_returns_only_train_and_development() -> None:
    train, development = load_frozen_train_development()

    assert len(train) == 360
    assert len(development) == 120
    assert {row["id"] for row in train}.isdisjoint(row["id"] for row in development)


def test_metrics_include_counts_and_honest_zero_support() -> None:
    result = evaluate_predictions(["en", "en"], ["en", "hi"], ["en", "hi", "bn"])

    assert result["sample_count"] == 2
    assert result["per_class"]["bn"]["support"] == 0
    assert result["per_class"]["bn"]["precision"] is None
    assert result["per_class"]["bn"]["recall"] is None
    assert result["confusion_matrix"]["counts"] == [[1, 1, 0], [0, 0, 0], [0, 0, 0]]


def test_frozen_loader_rejects_checksum_tampering(tmp_path) -> None:
    corpus = tmp_path / "tickets.jsonl"
    manifest = tmp_path / "splits.json"
    corpus.write_text("{}", encoding="utf-8")
    manifest.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="corpus checksum"):
        load_frozen_train_development(corpus, manifest)
