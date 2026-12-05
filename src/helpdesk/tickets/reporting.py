"""Server-rendered operational report route.

The parent application owns router registration.  Keeping this router separate
allows the report to be integrated without changing shared navigation or the
application entrypoint.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from starlette.responses import Response

from ..models import Category, IntakeSource, Queue, TicketStatus, Urgency
from ..reporting import (
    OperationalReportingService,
    ReportFilterError,
    ReportFilters,
    ReportingError,
)
from ..web import get_session_factory, templates

router = APIRouter()


def _date(value: str | None, field: str) -> date | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ReportFilterError(f"{field} must use YYYY-MM-DD") from exc


@router.get("/agent/reports", name="agent-reports")
def reports(
    request: Request,
    start_date: Annotated[str | None, Query(max_length=10)] = None,
    end_date: Annotated[str | None, Query(max_length=10)] = None,
    queue: Annotated[str | None, Query(max_length=64)] = None,
    status: Annotated[str | None, Query(max_length=16)] = None,
    urgency: Annotated[str | None, Query(max_length=16)] = None,
    operational_priority: Annotated[str | None, Query(max_length=16)] = None,
    category: Annotated[str | None, Query(max_length=32)] = None,
    source: Annotated[str | None, Query(max_length=32)] = None,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
) -> Response:
    try:
        filters = ReportFilters(
            start_date=_date(start_date, "start_date"),
            end_date=_date(end_date, "end_date"),
            queue_slug=queue or None,
            status=status or None,
            urgency=urgency or None,
            operational_priority=operational_priority or None,
            category=category or None,
            source=source or None,
        )
        report = OperationalReportingService(session_factory).build(filters)
    except ReportingError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    with session_factory() as session:
        queues = session.scalars(
            select(Queue).order_by(Queue.name.asc(), Queue.slug.asc())
        ).all()

    return templates.TemplateResponse(
        request=request,
        name="reporting.html",
        context={
            "report": report,
            "filters": filters,
            "query": filters.as_query(),
            "queues": queues,
            "statuses": [member.value for member in TicketStatus],
            "urgencies": [member.value for member in Urgency],
            "categories": [member.value for member in Category],
            "sources": [member.value for member in IntakeSource],
            "priorities": ["low", "normal", "high", "urgent"],
        },
    )
