from datetime import datetime, timezone

from helpdesk.presentation import (
    display_datetime,
    format_score,
    format_score_vector,
    iso_datetime,
)


def test_datetime_formatter_keeps_exact_iso_value_and_adds_explicit_utc_display():
    value = datetime(2026, 12, 3, 4, 5, 6, 123456, tzinfo=timezone.utc)

    assert iso_datetime(value) == "2026-12-03T04:05:06.123456+00:00"
    assert iso_datetime("2026-12-03T04:05:06.123456Z") == (
        "2026-12-03T04:05:06.123456Z"
    )
    assert display_datetime(value) == "Dec 3, 2026, 04:05 UTC"


def test_score_formatter_uses_compact_percentages():
    assert format_score(0.912345) == "91.2%"
    assert format_score(None) == "—"


def test_score_vector_formatter_uses_labeled_compact_percentages():
    assert format_score_vector({"urgent": 0.88, "normal": 0.12}) == (
        "Urgent 88.0%; Normal 12.0%"
    )
    assert format_score_vector(None) == "—"
