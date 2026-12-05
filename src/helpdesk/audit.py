"""Small transactional helper for authenticated administrative audit events."""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy.orm import Session

from .models import AuditEvent


def record_audit(
    session: Session,
    *,
    actor: str,
    action: str,
    entity_type: str,
    entity_id: str | int | None = None,
    details: Mapping[str, object] | None = None,
) -> AuditEvent:
    """Append one non-sensitive audit event to the caller's transaction."""

    event = AuditEvent(
        actor=actor,
        action=action,
        entity_type=entity_type,
        entity_id=None if entity_id is None else str(entity_id),
        details=dict(details or {}),
    )
    session.add(event)
    session.flush()
    return event
