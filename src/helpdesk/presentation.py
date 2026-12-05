"""Small presentation formatters shared by server-rendered templates."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any


def _as_datetime(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def iso_datetime(value: Any) -> str:
    """Return the exact ISO value used for machine-readable timestamp metadata."""

    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str):
        return value
    return "" if value is None else str(value)


def display_datetime(value: Any) -> str:
    """Return a concise, explicit-UTC timestamp for people reading the page."""

    parsed = _as_datetime(value)
    if parsed is None:
        return "—"
    display = parsed.astimezone(UTC)
    return f"{display:%b} {display.day}, {display.year}, {display:%H:%M} UTC"


def format_score(value: Any) -> str:
    """Format a unit-range score as a compact percentage."""

    if value is None:
        return "—"
    try:
        return f"{float(value) * 100:.1f}%"
    except (TypeError, ValueError):
        return "—"


def format_score_vector(value: Any) -> str:
    """Format a score mapping as labeled compact percentages."""

    if not isinstance(value, Mapping) or not value:
        return "—"
    return "; ".join(
        f"{str(label).replace('_', ' ').title()} {format_score(score)}"
        for label, score in value.items()
    )


def raw_json(value: Any) -> str:
    """Serialize evidence values for a human-expandable exact-value block."""

    return json.dumps(value, sort_keys=True)
