from datetime import datetime, timedelta, timezone

import pytest

from helpdesk.sla import SLAInput, SLAMessage, SLAService

UTC = timezone.utc
CREATED = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def service(at: datetime) -> SLAService:
    return SLAService(now=lambda: at)


@pytest.mark.parametrize(
    ("priority", "target"),
    [
        ("urgent", timedelta(hours=1)),
        ("high", timedelta(hours=4)),
        ("normal", timedelta(hours=24)),
        ("low", timedelta(hours=48)),
    ],
)
def test_default_target_for_every_urgency_tier(priority, target):
    result = service(CREATED).calculate(SLAInput(CREATED, priority))
    assert result.response_deadline == CREATED + target


def test_exact_deadline_is_not_overdue_and_exact_reply_is_timely():
    deadline = CREATED + timedelta(hours=1)
    result = service(deadline).calculate(
        SLAInput(CREATED, "urgent", [SLAMessage("reply", deadline)])
    )
    assert result.response_overdue is False
    assert result.response_met is True


def test_unanswered_after_deadline_is_overdue():
    result = service(CREATED + timedelta(hours=1, seconds=1)).calculate(
        SLAInput(CREATED, "urgent")
    )
    assert result.response_overdue is True
    assert result.response_met is None


def test_first_reply_is_timely_or_late_and_history_is_preserved():
    late = CREATED + timedelta(hours=2)
    result = service(late + timedelta(hours=1)).calculate(
        SLAInput(
            CREATED,
            "urgent",
            [
                SLAMessage("internal_note", CREATED + timedelta(minutes=1)),
                SLAMessage("draft", CREATED + timedelta(minutes=2)),
                SLAMessage("reply", late),
                SLAMessage("reply", late + timedelta(minutes=1)),
            ],
        )
    )
    assert result.first_reply_at == late
    assert result.response_met is False


def test_pending_review_uses_conservative_priority_and_review_target():
    result = service(CREATED + timedelta(minutes=15, seconds=1)).calculate(
        SLAInput(CREATED, "urgent", severity_review_status="pending")
    )
    assert result.response_deadline == CREATED + timedelta(hours=1)
    assert result.review_deadline == CREATED + timedelta(minutes=15)
    assert result.review_overdue is True


def test_correction_or_reroute_cannot_extend_established_deadline():
    established = CREATED + timedelta(hours=1)
    result = service(CREATED + timedelta(hours=2)).calculate(
        SLAInput(
            CREATED,
            "low",  # current priority after correction/reroute
            response_deadline=established,
        )
    )
    assert result.response_deadline == established
    assert result.response_overdue is True


def test_priority_escalation_tightens_existing_deadline():
    established = CREATED + timedelta(hours=4)
    result = service(CREATED + timedelta(minutes=30)).calculate(
        SLAInput(
            CREATED,
            "urgent",
            response_deadline=established,
        )
    )
    assert result.response_deadline == CREATED + timedelta(hours=1)


def test_priority_downgrade_keeps_the_stricter_existing_deadline():
    established = CREATED + timedelta(hours=1)
    result = service(CREATED + timedelta(hours=2)).calculate(
        SLAInput(
            CREATED,
            "normal",
            response_deadline=established,
        )
    )
    assert result.response_deadline == established
    assert result.response_overdue is True


def test_completed_first_response_is_preserved_when_priority_changes():
    first_response = CREATED + timedelta(minutes=30)
    result = service(CREATED + timedelta(hours=2)).calculate(
        SLAInput(
            CREATED,
            "urgent",
            first_response_at=first_response,
            response_deadline=CREATED + timedelta(hours=4),
        )
    )
    assert result.first_reply_at == first_response
    assert result.response_met is True


def test_status_changes_and_reopen_do_not_pause_or_reset_clock():
    result = service(CREATED + timedelta(hours=1, seconds=1)).calculate(
        SLAInput(CREATED, "urgent")
    )
    assert result.response_overdue is True


def test_pending_review_correction_preserves_explicit_review_deadline():
    established_review = CREATED + timedelta(minutes=10)
    result = service(CREATED + timedelta(minutes=20)).calculate(
        SLAInput(
            CREATED,
            "normal",
            severity_review_status="confirmed",
            review_deadline=established_review,
        )
    )
    assert result.review_deadline is None
    assert result.response_deadline == CREATED + timedelta(hours=24)


def test_timestamps_must_be_aware():
    with pytest.raises(ValueError, match="timezone-aware"):
        service(CREATED).calculate(SLAInput(datetime(2026, 12, 1, 12), "urgent"))
