import copy
import json

import pytest

from scripts.split_dataset import validate_split_assignments
from scripts.validate_dataset import (
    DatasetValidationError,
    validate_records,
)


def valid_record(record_id: str = "EN-0001") -> dict[str, str]:
    return {
        "id": record_id,
        "scenario_group": "EN-G0001",
        "subject": "A billing question",
        "body": "Please explain this charge.",
        "language": "en",
        "language_form": "english",
        "script": "latin",
        "category": "billing",
        "urgency": "normal",
    }


def test_validator_rejects_missing_field() -> None:
    record = valid_record()
    del record["body"]

    with pytest.raises(DatasetValidationError, match="missing fields"):
        validate_records([record])


def test_validator_rejects_invalid_label() -> None:
    record = valid_record()
    record["category"] = "not-a-category"

    with pytest.raises(DatasetValidationError, match="invalid category"):
        validate_records([record])


def test_validator_rejects_duplicate_id() -> None:
    first = valid_record()
    second = copy.deepcopy(first)
    second["subject"] = "A different subject"
    second["body"] = "A different body."

    with pytest.raises(DatasetValidationError, match="duplicate IDs"):
        validate_records([first, second])


def test_split_validator_rejects_group_leakage() -> None:
    first = valid_record()
    second = valid_record("EN-0002")
    second["subject"] = "Another billing question"
    second["body"] = "Please explain another charge."

    with pytest.raises(ValueError, match="scenario groups cross splits"):
        validate_split_assignments(
            [first, second],
            {"train": [first], "development": [second], "test": []},
        )


def test_valid_record_serializes_as_json() -> None:
    assert json.loads(json.dumps(valid_record()))["language_form"] == "english"
