import pytest

from helpdesk.classification.category import (
    CATEGORIES,
    CategoryPrediction,
    CharacterNgramCategoryClassifier,
    CombinedNgramCategoryClassifier,
    MajorityCategoryClassifier,
    evaluate_predictions,
)


def records() -> list[dict[str, str]]:
    return [
        {
            "subject": "Card charged twice",
            "body": "Please refund one payment.",
            "category": "billing",
        },
        {
            "subject": "Password reset",
            "body": "The reset email never arrived.",
            "category": "account",
        },
        {
            "subject": "App crashes",
            "body": "It closes after opening.",
            "category": "technical",
        },
        {
            "subject": "Unknown login",
            "body": "I see a device I do not recognize.",
            "category": "security",
        },
        {
            "subject": "Product question",
            "body": "Do you offer team training?",
            "category": "other",
        },
    ]


def test_majority_is_bounded_and_returns_contract_fields() -> None:
    train = records() + [
        {
            "subject": "Another charge",
            "body": "The invoice is wrong.",
            "category": "billing",
        }
    ]
    prediction = MajorityCategoryClassifier().fit(train).predict("Anything", "Anything")

    assert prediction.category == "billing"
    assert prediction.category_confidence == 2 / 6
    assert prediction.model_version
    assert set(CATEGORIES) == {"billing", "technical", "security", "account", "other"}


def test_character_model_uses_subject_and_body_and_predicts_known_fixture() -> None:
    classifier = CharacterNgramCategoryClassifier().fit(records())
    prediction = classifier.predict("Card payment", "The charge appeared twice.")

    assert prediction.category == "billing"
    assert 0 <= prediction.category_confidence <= 1
    assert prediction.model_version == "category-char-tfidf-logreg-v1"


def test_combined_model_has_same_narrow_prediction_contract() -> None:
    classifier = CombinedNgramCategoryClassifier().fit(records())
    prediction = classifier.predict("Unknown device", "Someone logged into my account.")

    assert prediction.category == "security"
    assert 0 <= prediction.category_confidence <= 1
    assert prediction.model_version


def test_evaluation_reports_count_accuracy_and_row_major_confusion() -> None:
    train = records()
    classifier = MajorityCategoryClassifier().fit(train)
    predictions = classifier.predict_many(train)
    result = evaluate_predictions(predictions, train)

    assert result["count"] == 5
    assert result["accuracy"] == 1 / 5
    matrix = result["confusion_matrix"]
    assert matrix["billing"]["billing"] == 1
    assert matrix["account"]["billing"] == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"category": "unknown", "category_confidence": 0.5, "model_version": "v1"},
        {"category": "billing", "category_confidence": -0.1, "model_version": "v1"},
        {"category": "billing", "category_confidence": 1.1, "model_version": "v1"},
        {"category": "billing", "category_confidence": 0.5, "model_version": " "},
    ],
)
def test_prediction_rejects_values_outside_the_contract(kwargs) -> None:
    with pytest.raises(ValueError):
        CategoryPrediction(**kwargs)
