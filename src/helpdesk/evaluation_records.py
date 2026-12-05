"""Append-only durable records for bounded AI-R02 evaluation attempts."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping

RETRYABLE_STATUSES = frozenset({"not_run", "resource_gate_interruption", "timeout"})
VALID_STATUSES = frozenset(
    {
        "success",
        "timeout",
        "invalid_structured_output",
        "invalid_evidence",
        "provider_failure",
        "resource_gate_interruption",
        "not_run",
    }
)


def utc_timestamp() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True)
class EvaluationRecord:
    case_id: str
    phase: str
    arm: str
    status: str
    observed_at: str
    attempt: int = 1
    latency_ms: float | None = None
    provider_id: str | None = None
    model_id: str | None = None
    token_usage: Mapping[str, Any] | None = None
    raw_response: str | None = None
    output: Mapping[str, Any] | str | None = None
    failure: Mapping[str, Any] | None = None
    validation_error: Mapping[str, Any] | None = None
    resource_observation: Mapping[str, Any] | None = None
    error: str | None = None
    finish_reason: str | None = None

    def __post_init__(self) -> None:
        if not self.case_id or not self.phase or not self.arm:
            raise ValueError("case_id, phase, and arm are required")
        if self.status not in VALID_STATUSES:
            raise ValueError(f"unsupported evaluation status: {self.status}")
        if self.attempt < 1:
            raise ValueError("attempt must be positive")

    @property
    def key(self) -> tuple[str, str, str]:
        return self.case_id, self.phase, self.arm

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


class DurableEvaluationStore:
    """Append-only JSONL store with terminal-record-aware resume behavior."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def records(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        rows: list[dict[str, Any]] = []
        for line_number, line in enumerate(
            self.path.read_text(encoding="utf-8").splitlines(), 1
        ):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"invalid evaluation record at line {line_number}"
                ) from exc
            if not isinstance(row, dict):
                raise ValueError(
                    f"evaluation record at line {line_number} is not an object"
                )
            rows.append(row)
        return rows

    def latest(self) -> dict[tuple[str, str, str], dict[str, Any]]:
        latest: dict[tuple[str, str, str], dict[str, Any]] = {}
        for row in self.records():
            key = (row.get("case_id"), row.get("phase"), row.get("arm"))
            if not all(isinstance(part, str) and part for part in key):
                raise ValueError("evaluation record key is incomplete")
            latest[key] = row
        return latest

    def terminal(self, key: tuple[str, str, str]) -> dict[str, Any] | None:
        row = self.latest_record(key)
        if row is None or row.get("status") in RETRYABLE_STATUSES:
            return None
        failure = row.get("failure")
        if (
            row.get("status") == "provider_failure"
            and isinstance(failure, Mapping)
            and failure.get("retryable") is True
        ):
            return None
        return row

    def latest_record(self, key: tuple[str, str, str]) -> dict[str, Any] | None:
        return self.latest().get(key)

    def append(self, record: EvaluationRecord) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(record.to_json(), ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def append_if_incomplete(self, record: EvaluationRecord) -> bool:
        """Append unless a terminal record already exists for this case arm."""

        if self.terminal(record.key) is not None:
            return False
        self.append(record)
        return True

    def next_attempt(self, key: tuple[str, str, str]) -> int:
        attempts = [
            int(row.get("attempt", 1))
            for row in self.records()
            if (row.get("case_id"), row.get("phase"), row.get("arm")) == key
        ]
        return max(attempts, default=0) + 1
