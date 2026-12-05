"""Unregistered administrator-only settings routes.

The parent application must explicitly include ``router`` after choosing a
repository and audit adapter.  This module has no import-time app mutation.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from ..auth.dependencies import require_capability
from ..auth.models import UserAccount
from ..auth.service import Capability
from ..request_security import csrf_protect
from ..web import get_session_factory
from .persistence import SqlSettingsStore
from .service import (
    SettingsActor,
    SettingsPersistenceRequired,
    SettingsService,
)

router = APIRouter(prefix="/admin/settings", tags=["settings"])


def get_settings_service() -> SettingsService:
    """Build the application-backed settings service."""

    store = SqlSettingsStore(get_session_factory())
    return SettingsService(repository=store, audit_sink=store)


def _actor(account: UserAccount) -> SettingsActor:
    return SettingsActor(reference=f"user:{account.id}", role=account.role)


@router.get("")
def get_settings(
    request: Request,
    account: Annotated[
        UserAccount, Depends(require_capability(Capability.MANAGE_USERS))
    ],
    service: Annotated[SettingsService, Depends(get_settings_service)],
) -> dict[str, object]:
    del request
    return service.redacted_snapshot(actor=_actor(account))


@router.post("")
def update_settings(
    changes: dict[str, object],
    account: Annotated[
        UserAccount, Depends(require_capability(Capability.MANAGE_USERS))
    ],
    service: Annotated[SettingsService, Depends(get_settings_service)],
    _: None = Depends(csrf_protect),
) -> dict[str, object]:
    try:
        updated = service.update(actor=_actor(account), changes=changes)
    except SettingsPersistenceRequired as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="settings persistence is not configured",
        ) from exc
    except (PermissionError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="settings change rejected",
        ) from exc
    return updated.redacted()
