"""Explicit SQLite engine and session lifecycle helpers."""

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from .models import Base

DEFAULT_DATABASE_URL = "sqlite:///helpdesk.db"
DATABASE_URL_ENV = "HELPDESK_DATABASE_URL"


def database_url(database_location: str | Path | None = None) -> str:
    """Resolve a SQLite URL from an explicit location or environment setting."""

    location = database_location or os.getenv(DATABASE_URL_ENV)
    if location is None:
        return DEFAULT_DATABASE_URL
    location = str(location)
    if "://" in location:
        return location
    return f"sqlite:///{Path(location).resolve().as_posix()}"


def create_db_engine(
    database_location: str | Path | None = None, *, echo: bool = False
) -> Engine:
    """Create an engine and install foreign-key enforcement for every connection."""

    url = database_url(database_location)
    kwargs: dict[str, object] = {"echo": echo, "future": True}
    if url.startswith("sqlite:"):
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite:"):

        @event.listens_for(engine, "connect")
        def _enable_sqlite_foreign_keys(dbapi_connection: object, _: object) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


def create_schema(engine: Engine) -> None:
    """Create tables explicitly; importing this module never creates them."""

    # Authentication models are imported at the schema boundary so every
    # explicit test/install schema includes revocable sessions consistently.
    from .auth import models as _auth_models  # noqa: F401

    Base.metadata.create_all(engine)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Return a factory whose sessions are explicitly owned by the caller."""

    return sessionmaker(bind=engine, class_=Session, expire_on_commit=False)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Yield one transaction and close its session on both success and failure."""

    with factory() as session:
        with session.begin():
            yield session
