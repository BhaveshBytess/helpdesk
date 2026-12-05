"""Pure first-response SLA policy.

This module deliberately has no database or web dependencies.  The parent
workspace can adapt persisted Ticket and Message rows to the small immutable
inputs below without making SLA calculation depend on ORM state or wall-clock
calls hidden inside a request.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

UTC = timezone.utc


@dataclass(frozen=True)
class SLAConfig:
    """The complete, explicit response/review target configuration."""

    response_targets: Mapping[str, timedelta] = field(
        default_factory=lambda: {
            "urgent": timedelta(hours=1),
            "high": timedelta(hours=4),
            "normal": timedelta(hours=24),
            "low": timedelta(hours=48),
        }
    )
    severe_review_target: timedelta = timedelta(minutes=15)

    def __post_init__(self) -> None:
        targets = self.response_targets
        expected = {"urgent", "high", "normal", "low"}
        if set(targets) != expected or any(
            not isinstance(value, timedelta) or value <= timedelta(0)
            for value in targets.values()
        ):
            raise ValueError(
                "response_targets must define four positive urgency targets"
            )
        if self.severe_review_target <= timedelta(0):
            raise ValueError("severe_review_target must be positive")


@dataclass(frozen=True)
class SLAMessage:
    """The fields needed to decide whether a message is a qualifying reply."""

    message_type: str
    created_at: datetime


@dataclass(frozen=True)
class SLAInput:
    """A snapshot assembled from persisted ticket/message data.

    ``response_deadline`` and ``review_deadline`` are server-persisted values
    when present.  The response value is a floor: a stricter current-priority
    candidate may tighten it, but no correction or reroute can extend it.
    """

    created_at: datetime
    operational_priority: str
    messages: Iterable[SLAMessage] = ()
    severity_review_status: str = "not_required"
    response_deadline: datetime | None = None
    review_deadline: datetime | None = None
    first_response_at: datetime | None = None


@dataclass(frozen=True)
class SLAResult:
    response_deadline: datetime
    review_deadline: datetime | None
    first_reply_at: datetime | None
    response_met: bool | None
    response_overdue: bool
    review_overdue: bool
    pending_severity_review: bool


class SLAService:
    """Calculate first-response SLA state using an injected current time."""

    def __init__(
        self,
        config: SLAConfig | None = None,
        *,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config or SLAConfig()
        self._now = now or (lambda: datetime.now(UTC))

    def calculate(self, snapshot: SLAInput) -> SLAResult:
        created = _utc(snapshot.created_at)
        now = _utc(self._now())
        if now < created:
            raise ValueError("current time cannot precede ticket creation")

        priority = str(snapshot.operational_priority).lower()
        try:
            target = self.config.response_targets[priority]
        except KeyError as exc:
            raise ValueError(f"unknown operational priority: {priority}") from exc

        candidate_deadline = created + target
        existing_deadline = (
            _utc(snapshot.response_deadline)
            if snapshot.response_deadline is not None
            else None
        )
        response_deadline = (
            min(existing_deadline, candidate_deadline)
            if existing_deadline is not None
            else candidate_deadline
        )
        if response_deadline < created:
            raise ValueError("response deadline cannot precede ticket creation")

        pending_review = snapshot.severity_review_status == "pending"
        if pending_review:
            review_deadline = (
                _utc(snapshot.review_deadline)
                if snapshot.review_deadline is not None
                else created + self.config.severe_review_target
            )
            if review_deadline < created:
                raise ValueError("review deadline cannot precede ticket creation")
        else:
            review_deadline = None

        if snapshot.first_response_at is not None:
            first_reply = _utc(snapshot.first_response_at)
        else:
            replies = (
                _utc(message.created_at)
                for message in snapshot.messages
                if str(message.message_type).lower() == "reply"
            )
            first_reply = min(replies, default=None)
        if first_reply is not None and first_reply < created:
            raise ValueError("first response cannot precede ticket creation")
        # A reply after the deadline is still preserved as the first reply and
        # is classified late; no later reply can replace that history.
        met = None if first_reply is None else first_reply <= response_deadline
        return SLAResult(
            response_deadline=response_deadline,
            review_deadline=review_deadline,
            first_reply_at=first_reply,
            response_met=met,
            response_overdue=first_reply is None and now > response_deadline,
            review_overdue=pending_review and now > review_deadline,
            pending_severity_review=pending_review,
        )


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("SLA timestamps must be timezone-aware UTC timestamps")
    return value.astimezone(UTC)
