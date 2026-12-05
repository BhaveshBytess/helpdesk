"""SQLite persistence and audit adapters for administrator settings."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timezone

from sqlalchemy.orm import Session, sessionmaker

from .. import db
from ..audit import record_audit
from ..models import ApplicationSettings
from .service import SettingsActor


class SqlSettingsStore:
    """Persist non-secret settings and their audit event in one transaction."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory

    def load(self) -> Mapping[str, object]:
        with self.session_factory() as session:
            row = session.get(ApplicationSettings, 1)
            return {} if row is None else dict(row.values)

    def save(self, values: Mapping[str, object]) -> None:
        with db.session_scope(self.session_factory) as session:
            self._save_row(session, values, updated_by=None)

    def save_with_audit(
        self,
        values: Mapping[str, object],
        *,
        actor: SettingsActor,
        changed_keys: tuple[str, ...],
    ) -> None:
        with db.session_scope(self.session_factory) as session:
            self._save_row(session, values, updated_by=actor.reference)
            record_audit(
                session,
                actor=actor.reference,
                action="application_settings_updated",
                entity_type="application_settings",
                entity_id="1",
                details={"changed_keys": list(changed_keys)},
            )

    def record_settings_change(
        self,
        *,
        actor: SettingsActor,
        changed_keys: tuple[str, ...],
    ) -> None:
        with db.session_scope(self.session_factory) as session:
            record_audit(
                session,
                actor=actor.reference,
                action="application_settings_updated",
                entity_type="application_settings",
                entity_id="1",
                details={"changed_keys": list(changed_keys)},
            )

    @staticmethod
    def _save_row(
        session: Session,
        values: Mapping[str, object],
        *,
        updated_by: str | None,
    ) -> None:
        row = session.get(ApplicationSettings, 1)
        if row is None:
            row = ApplicationSettings(
                id=1,
                values=dict(values),
                updated_at=_utc_now(),
                updated_by=updated_by,
            )
            session.add(row)
        else:
            row.values = dict(values)
            row.updated_at = _utc_now()
            row.updated_by = updated_by


def _utc_now():
    from datetime import datetime

    return datetime.now(timezone.utc)
