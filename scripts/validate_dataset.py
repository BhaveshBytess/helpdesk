"""Validation helpers for the synthetic helpdesk ticket corpus."""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable

REQUIRED_FIELDS = frozenset(
    {
        "id",
        "scenario_group",
        "subject",
        "body",
        "language",
        "language_form",
        "script",
        "category",
        "urgency",
    }
)
LANGUAGES = frozenset({"en", "hi", "bn"})
LANGUAGE_FORMS = frozenset({"english", "hindi", "hinglish", "bangla", "banglish"})
SCRIPTS = frozenset({"latin", "devanagari", "bengali", "mixed"})
CATEGORIES = frozenset({"billing", "technical", "security", "account", "other"})
URGENCIES = frozenset({"low", "normal", "high", "urgent"})
FORM_SPEC = {
    "english": ("en", "latin"),
    "hindi": ("hi", "native"),
    "hinglish": ("hi", "latin"),
    "bangla": ("bn", "native"),
    "banglish": ("bn", "latin"),
}

_DEVANAGARI = re.compile(r"[\u0900-\u097f]")
_BENGALI = re.compile(r"[\u0980-\u09ff]")
_LATIN = re.compile(r"[A-Za-z]")
_NON_ALNUM = re.compile(r"[^\w]+", re.UNICODE)


class DatasetValidationError(ValueError):
    """Raised when corpus data violates the approved dataset contract."""


def normalize_text(value: str) -> str:
    """Normalize text for exact duplicate detection."""

    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(_NON_ALNUM.sub(" ", normalized).split())


def read_jsonl(path: Path) -> list[dict[str, object]]:
    """Read JSON objects from a UTF-8 JSONL file."""

    records: list[dict[str, object]] = []
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise DatasetValidationError(
                f"{path}:{line_number}: invalid JSON: {exc.msg}"
            ) from exc
        if not isinstance(record, dict):
            raise DatasetValidationError(
                f"{path}:{line_number}: record must be a JSON object"
            )
        records.append(record)
    return records


def _validate_script(record: dict[str, object], errors: list[str]) -> None:
    text = f"{record['subject']} {record['body']}"
    form = record["language_form"]
    script = record["script"]
    has_devanagari = bool(_DEVANAGARI.search(text))
    has_bengali = bool(_BENGALI.search(text))
    has_latin = bool(_LATIN.search(text))

    if form in {"english", "hinglish", "banglish"}:
        if script != "latin" or has_devanagari or has_bengali:
            errors.append(f"{record['id']}: invalid Latin-script evidence")
        return

    if form == "hindi":
        if script not in {"devanagari", "mixed"} or not has_devanagari:
            errors.append(f"{record['id']}: invalid Hindi script evidence")
        if script == "devanagari" and has_latin:
            errors.append(f"{record['id']}: devanagari record contains Latin letters")
        return

    if script not in {"bengali", "mixed"} or not has_bengali:
        errors.append(f"{record['id']}: invalid Bangla script evidence")
    if script == "bengali" and has_latin:
        errors.append(f"{record['id']}: Bengali record contains Latin letters")


def validate_records(
    records: Iterable[dict[str, object]],
    *,
    expected_count: int | None = None,
    require_distribution: bool = False,
) -> list[dict[str, object]]:
    """Validate records and return them as a concrete list."""

    materialized = list(records)
    errors: list[str] = []
    if expected_count is not None and len(materialized) != expected_count:
        errors.append(f"expected {expected_count} records, found {len(materialized)}")

    ids: list[object] = []
    normalized_pairs: list[str] = []
    groups: defaultdict[str, list[dict[str, object]]] = defaultdict(list)
    for index, record in enumerate(materialized, start=1):
        missing = REQUIRED_FIELDS - record.keys()
        extra = record.keys() - REQUIRED_FIELDS
        if missing:
            errors.append(f"record {index}: missing fields {sorted(missing)}")
        if extra:
            errors.append(f"record {index}: unexpected fields {sorted(extra)}")
        if missing or extra:
            continue

        ids.append(record["id"])
        normalized_pairs.append(
            f"{normalize_text(str(record['subject']))}\n"
            f"{normalize_text(str(record['body']))}"
        )
        groups[str(record["scenario_group"])].append(record)

        for field in ("id", "scenario_group", "subject", "body"):
            if not isinstance(record[field], str) or not record[field].strip():
                errors.append(f"record {index}: {field} must be nonempty text")
        if record["language"] not in LANGUAGES:
            errors.append(f"{record['id']}: invalid language")
        if record["language_form"] not in LANGUAGE_FORMS:
            errors.append(f"{record['id']}: invalid language_form")
        if record["script"] not in SCRIPTS:
            errors.append(f"{record['id']}: invalid script")
        if record["category"] not in CATEGORIES:
            errors.append(f"{record['id']}: invalid category")
        if record["urgency"] not in URGENCIES:
            errors.append(f"{record['id']}: invalid urgency")

        if record["language_form"] in FORM_SPEC:
            expected_language, expected_script = FORM_SPEC[record["language_form"]]
            if record["language"] != expected_language:
                errors.append(f"{record['id']}: language/form mismatch")
            if expected_script == "latin" and record["script"] != "latin":
                errors.append(f"{record['id']}: expected Latin script")
        _validate_script(record, errors)

    duplicates = [value for value, count in Counter(ids).items() if count > 1]
    if duplicates:
        errors.append(f"duplicate IDs: {duplicates[:5]}")
    duplicate_pairs = [
        value for value, count in Counter(normalized_pairs).items() if count > 1
    ]
    if duplicate_pairs:
        errors.append(
            f"duplicate normalized subject/body pairs: {len(duplicate_pairs)}"
        )

    for group_id, group in groups.items():
        categories = {record["category"] for record in group}
        if len(categories) != 1:
            errors.append(f"scenario group {group_id} crosses categories")

    if require_distribution:
        if len(materialized) != 600:
            errors.append("canonical corpus must contain exactly 600 records")
        complete_records = [
            record for record in materialized if REQUIRED_FIELDS <= record.keys()
        ]
        form_counts = Counter(record["language_form"] for record in complete_records)
        if form_counts != Counter({form: 120 for form in FORM_SPEC}):
            errors.append(f"language-form distribution is {dict(form_counts)}")
        category_counts = Counter(record["category"] for record in complete_records)
        if category_counts != Counter({category: 120 for category in CATEGORIES}):
            errors.append(f"category distribution is {dict(category_counts)}")
        for form in FORM_SPEC:
            counts = Counter(
                record["category"]
                for record in complete_records
                if record["language_form"] == form
            )
            if counts != Counter({category: 24 for category in CATEGORIES}):
                errors.append(f"{form} category distribution is {dict(counts)}")
            urgencies = {
                record["urgency"]
                for record in complete_records
                if record["language_form"] == form
            }
            if urgencies != URGENCIES:
                errors.append(f"{form} does not contain all urgency classes")

    if errors:
        raise DatasetValidationError("\n".join(errors))
    return materialized


def validate_path(
    path: Path, *, require_distribution: bool = False
) -> list[dict[str, object]]:
    """Validate one JSONL path."""

    return validate_records(
        read_jsonl(path),
        expected_count=600 if require_distribution else None,
        require_distribution=require_distribution,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--canonical", action="store_true")
    args = parser.parse_args()
    records = validate_path(args.path, require_distribution=args.canonical)
    print(f"PASS {args.path}: {len(records)} records")


if __name__ == "__main__":
    main()
