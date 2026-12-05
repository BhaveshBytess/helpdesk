"""Shared server-rendered web dependencies."""

from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker
from starlette.templating import Jinja2Templates

from .db import create_db_engine, create_session_factory
from .presentation import (
    display_datetime,
    format_score,
    format_score_vector,
    iso_datetime,
    raw_json,
)
from .request_security import csrf_token

_session_factory: sessionmaker[Session] | None = None
templates = Jinja2Templates(
    directory=str(Path(__file__).resolve().parent / "templates")
)
templates.env.globals["csrf_token"] = csrf_token
templates.env.filters.update(
    {
        "display_datetime": display_datetime,
        "format_score": format_score,
        "format_score_vector": format_score_vector,
        "iso_datetime": iso_datetime,
        "raw_json": raw_json,
    }
)


def get_session_factory() -> sessionmaker[Session]:
    """Return the lazily-created application session factory."""

    global _session_factory
    if _session_factory is None:
        _session_factory = create_session_factory(create_db_engine())
    return _session_factory
