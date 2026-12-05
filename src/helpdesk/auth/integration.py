"""Explicit parent integration seams for the isolated auth package."""

from __future__ import annotations

from sqlalchemy import MetaData


def register_auth_models() -> MetaData:
    """Return isolated auth metadata for schema/migration use.

    The parent must import this metadata when composing schema creation or
    Alembic's target metadata.  It is intentionally separate from the existing
    helpdesk metadata so importing auth cannot change D1-D3 behavior.
    """

    from .models import AuthBase

    return AuthBase.metadata
