"""Create deterministic, group-preserving train/development/test splits."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable

try:
    from scripts.validate_dataset import validate_path, validate_records
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    from validate_dataset import validate_path, validate_records

SPLIT_FORMAT_VERSION = "1"
DEFAULT_SEED = 20261201
SPLIT_NAMES = ("train", "development", "test")


def _stable_key(seed: int, group_id: str) -> str:
    return hashlib.sha256(f"{seed}:{group_id}".encode()).hexdigest()


def split_records(
    records: Iterable[dict[str, object]], *, seed: int = DEFAULT_SEED
) -> dict[str, list[dict[str, object]]]:
    """Assign records to exact, balanced, group-preserving splits."""

    materialized = validate_records(
        records, expected_count=600, require_distribution=True
    )
    groups: defaultdict[str, list[dict[str, object]]] = defaultdict(list)
    for record in materialized:
        groups[str(record["scenario_group"])].append(record)

    split_records_by_name: dict[str, list[dict[str, object]]] = {
        name: [] for name in SPLIT_NAMES
    }
    target_records = {"train": 360, "development": 120, "test": 120}
    total_forms = Counter(str(record["language_form"]) for record in materialized)
    total_categories = Counter(str(record["category"]) for record in materialized)
    total_urgencies = Counter(str(record["urgency"]) for record in materialized)
    target_forms = {
        name: {
            form: total * target_records[name] // len(materialized)
            for form, total in total_forms.items()
        }
        for name in SPLIT_NAMES
    }
    target_categories = {
        name: {
            category: total * target_records[name] // len(materialized)
            for category, total in total_categories.items()
        }
        for name in SPLIT_NAMES
    }
    target_urgencies = {
        name: {
            urgency: total * target_records[name] / len(materialized)
            for urgency, total in total_urgencies.items()
        }
        for name in SPLIT_NAMES
    }
    counts = Counter()
    form_counts: dict[str, Counter[str]] = {name: Counter() for name in SPLIT_NAMES}
    category_counts: dict[str, Counter[str]] = {name: Counter() for name in SPLIT_NAMES}

    def add_group(split_name: str, group: list[dict[str, object]]) -> None:
        split_records_by_name[split_name].extend(group)
        counts[split_name] += len(group)
        form_counts[split_name].update(str(record["language_form"]) for record in group)
        category_counts[split_name].update(str(record["category"]) for record in group)

    def group_score(
        split_name: str,
        group: list[dict[str, object]],
        group_forms: Counter[str],
        group_categories: Counter[str],
        group_urgencies: Counter[str],
    ) -> float:
        form_score = sum(
            (
                (
                    form_counts[split_name][form]
                    + group_forms[form]
                    - target_forms[split_name][form]
                )
                / max(target_forms[split_name][form], 1)
            )
            ** 2
            for form in total_forms
        )
        category_score = sum(
            (
                (
                    category_counts[split_name][category]
                    + group_categories[category]
                    - target_categories[split_name][category]
                )
                / max(target_categories[split_name][category], 1)
            )
            ** 2
            for category in total_categories
        )
        urgency_score = sum(
            (
                (
                    Counter(
                        record["urgency"]
                        for record in split_records_by_name[split_name]
                    )[urgency]
                    + group_urgencies[urgency]
                    - target_urgencies[split_name][urgency]
                )
                / max(target_urgencies[split_name][urgency], 1)
            )
            ** 2
            for urgency in total_urgencies
        )
        return form_score + category_score + urgency_score

    ordered_groups = sorted(
        groups.items(),
        key=lambda item: (-len(item[1]), _stable_key(seed, item[0])),
    )
    special_groups = [
        (group_id, group)
        for group_id, group in ordered_groups
        if len(group) > 1 or len({str(record["language_form"]) for record in group}) > 1
    ]
    for group_id, group in special_groups:
        group_forms = Counter(str(record["language_form"]) for record in group)
        group_categories = Counter(str(record["category"]) for record in group)
        group_urgencies = Counter(str(record["urgency"]) for record in group)
        candidates = [
            split_name
            for split_name in SPLIT_NAMES
            if all(
                form_counts[split_name][form] + count <= target_forms[split_name][form]
                for form, count in group_forms.items()
            )
        ]
        if not candidates:
            raise ValueError(f"no split can fit scenario group {group_id}")
        selected = min(
            candidates,
            key=lambda name: (
                group_score(
                    name, group, group_forms, group_categories, group_urgencies
                ),
                SPLIT_NAMES.index(name),
            ),
        )
        add_group(selected, group)

    singleton_groups: defaultdict[str, list[tuple[str, list[dict[str, object]]]]] = (
        defaultdict(list)
    )
    for group_id, group in ordered_groups:
        if (group_id, group) in special_groups:
            continue
        form = str(group[0]["language_form"])
        singleton_groups[form].append((group_id, group))
    for form in sorted(singleton_groups):
        for group_id, group in singleton_groups[form]:
            group_categories = Counter(str(record["category"]) for record in group)
            group_urgencies = Counter(str(record["urgency"]) for record in group)
            candidates = [
                split_name
                for split_name in SPLIT_NAMES
                if form_counts[split_name][form] + 1 <= target_forms[split_name][form]
            ]
            if not candidates:
                raise ValueError(f"no split can fit singleton group {group_id}")
            selected = min(
                candidates,
                key=lambda name: (
                    group_score(
                        name,
                        group,
                        Counter({form: 1}),
                        group_categories,
                        group_urgencies,
                    ),
                    SPLIT_NAMES.index(name),
                ),
            )
            add_group(selected, group)

    for split_name in SPLIT_NAMES:
        split_records_by_name[split_name].sort(key=lambda record: str(record["id"]))
    validate_split_assignments(materialized, split_records_by_name)
    return split_records_by_name


def validate_split_assignments(
    records: Iterable[dict[str, object]],
    splits: dict[str, list[dict[str, object]]],
) -> None:
    """Validate exclusivity, completeness, group integrity, and distributions."""

    expected_ids = {str(record["id"]) for record in records}
    assigned_ids = [str(record["id"]) for split in splits.values() for record in split]
    if set(assigned_ids) != expected_ids or len(assigned_ids) != len(set(assigned_ids)):
        raise ValueError("split IDs are not a complete, mutually exclusive partition")

    group_locations: defaultdict[str, set[str]] = defaultdict(set)
    for split_name, split in splits.items():
        for record in split:
            group_locations[str(record["scenario_group"])].add(split_name)
    leaked = [
        group for group, locations in group_locations.items() if len(locations) > 1
    ]
    if leaked:
        raise ValueError(f"scenario groups cross splits: {leaked[:5]}")

    expected_counts = {"train": 360, "development": 120, "test": 120}
    for name, expected_count in expected_counts.items():
        if len(splits.get(name, [])) != expected_count:
            raise ValueError(
                f"{name} expected {expected_count}, found {len(splits.get(name, []))}"
            )
        forms = {str(record["language_form"]) for record in splits[name]}
        categories = {str(record["category"]) for record in splits[name]}
        if forms != set(("english", "hindi", "hinglish", "bangla", "banglish")):
            raise ValueError(f"{name} does not represent every language form")
        if categories != {"billing", "technical", "security", "account", "other"}:
            raise ValueError(f"{name} does not represent every category")


def write_split_manifest(
    corpus_path: Path,
    manifest_path: Path,
    *,
    seed: int = DEFAULT_SEED,
) -> dict[str, object]:
    """Validate a canonical corpus and write its deterministic split manifest."""

    records = validate_path(corpus_path, require_distribution=True)
    splits = split_records(records, seed=seed)
    corpus_sha256 = hashlib.sha256(corpus_path.read_bytes()).hexdigest()
    manifest = {
        "split_format_version": SPLIT_FORMAT_VERSION,
        "seed": seed,
        "corpus_sha256": corpus_sha256,
        "train": [record["id"] for record in splits["train"]],
        "development": [record["id"] for record in splits["development"]],
        "test": [record["id"] for record in splits["test"]],
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=Path("data/tickets.jsonl"))
    parser.add_argument("--manifest", type=Path, default=Path("data/splits.json"))
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args()
    manifest = write_split_manifest(args.corpus, args.manifest, seed=args.seed)
    print(
        "PASS split manifest:",
        {name: len(manifest[name]) for name in SPLIT_NAMES},
        "corpus_sha256=",
        manifest["corpus_sha256"],
    )


if __name__ == "__main__":
    main()
