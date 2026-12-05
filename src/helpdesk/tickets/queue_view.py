"""Server-rendered, bounded agent inbox view."""

from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, selectinload, sessionmaker
from starlette.responses import Response

from ..models import Queue, Ticket, TicketStatus
from ..models.base import utc_now
from ..routing_review import routing_review_context
from ..sla_persistence import sla_context
from ..web import get_session_factory, templates

router = APIRouter()

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def _value(value: object) -> str:
    return str(getattr(value, "value", value))


def _query_string(filters: dict[str, str | int | None]) -> str:
    values = [
        (key, str(value)) for key, value in filters.items() if value not in (None, "")
    ]
    encoded = urlencode(values)
    return f"?{encoded}" if encoded else ""


@router.get("/agent/queues", name="agent-queues")
def queues(
    request: Request,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    selected_queue: Annotated[str | None, Query(alias="queue")] = None,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    severity_filter: Annotated[str | None, Query(alias="severity")] = None,
    urgency_filter: Annotated[str | None, Query(alias="urgency")] = None,
    priority_filter: Annotated[str | None, Query(alias="operational_priority")] = None,
    priority_alias: Annotated[str | None, Query(alias="priority")] = None,
    search: Annotated[str | None, Query(max_length=200)] = None,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
) -> Response:
    """Render persisted queues and a filtered, deterministically ordered inbox."""

    priority_filter = priority_filter or priority_alias
    status_values = {member.value for member in TicketStatus}
    valid_status = status_filter if status_filter in status_values else None
    valid_severity = (
        severity_filter
        if severity_filter in {"pending", "not_required", "confirmed", "corrected"}
        else None
    )
    valid_urgency = (
        urgency_filter
        if urgency_filter in {"low", "normal", "high", "urgent"}
        else None
    )
    valid_priority = (
        priority_filter
        if priority_filter in {"low", "normal", "high", "urgent"}
        else None
    )
    normalized_search = search.strip() if search else None
    with session_factory() as session:
        queue_rows = session.execute(
            select(Queue, func.count(Ticket.id))
            .outerjoin(Ticket, Ticket.queue_id == Queue.id)
            .group_by(Queue.id)
            .order_by(Queue.name.asc(), Queue.slug.asc())
        ).all()
        queue_data = [
            {"slug": queue.slug, "name": queue.name, "ticket_count": count}
            for queue, count in queue_rows
        ]
        queue_slugs = {queue["slug"] for queue in queue_data}
        invalid_queue = (
            selected_queue
            if selected_queue not in (None, "all") and selected_queue not in queue_slugs
            else None
        )
        active_queue = (
            selected_queue
            if selected_queue not in (None, "all") and invalid_queue is None
            else None
        )

        conditions = []
        if active_queue is not None:
            conditions.append(Queue.slug == active_queue)
        if valid_status is not None:
            conditions.append(Ticket.status == valid_status)
        if valid_severity is not None:
            conditions.append(Ticket.severity_review_status == valid_severity)
        if valid_urgency is not None:
            conditions.append(Ticket.urgency == valid_urgency)
        if valid_priority is not None:
            conditions.append(Ticket.operational_priority == valid_priority)
        if normalized_search:
            conditions.append(
                or_(
                    Ticket.ticket_number.ilike(f"%{normalized_search}%"),
                    Ticket.subject.ilike(f"%{normalized_search}%"),
                )
            )
        if invalid_queue is not None or not queue_data:
            total_tickets = 0
            ticket_rows = []
        else:
            count_query = (
                select(func.count())
                .select_from(Ticket)
                .join(Queue, Ticket.queue_id == Queue.id)
            )
            if conditions:
                count_query = count_query.where(*conditions)
            total_tickets = session.scalar(count_query) or 0

            ticket_query = (
                select(Ticket, Queue)
                .options(
                    selectinload(Ticket.messages),
                    selectinload(Ticket.corrections),
                )
                .join(Queue, Ticket.queue_id == Queue.id)
                .order_by(
                    case(
                        (Ticket.severity_review_status == "pending", 0),
                        else_=1,
                    ),
                    case(
                        (Ticket.operational_priority == "urgent", 1),
                        (Ticket.operational_priority == "high", 2),
                        (Ticket.operational_priority == "normal", 3),
                        (Ticket.operational_priority == "low", 4),
                        else_=5,
                    ),
                    Ticket.created_at.desc(),
                    Ticket.id.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
            if conditions:
                ticket_query = ticket_query.where(*conditions)
            ticket_rows = session.execute(ticket_query).all()

        filters = {
            "status": valid_status,
            "severity": valid_severity,
            "urgency": valid_urgency,
            "operational_priority": valid_priority,
            "search": normalized_search,
        }
        back_query = _query_string(
            {
                "queue": active_queue,
                **filters,
                "page": page,
                "page_size": page_size,
            }
        )
        server_now = utc_now()
        ticket_data = [
            {
                "number": ticket.ticket_number,
                "subject": ticket.subject,
                "status": _value(ticket.status),
                "queue": queue.name,
                "created_at": ticket.created_at,
                "classification": (
                    _value(ticket.category) if ticket.category is not None else None
                ),
                "urgency": _value(ticket.urgency)
                if ticket.urgency is not None
                else None,
                "operational_priority": ticket.operational_priority,
                "operational_priority_provisional": (
                    ticket.operational_priority_provisional
                ),
                "severity_review_status": ticket.severity_review_status,
                "sla": sla_context(ticket, now=server_now),
                "security_review_required": bool(ticket.security_review_required),
                "routing_review": routing_review_context(
                    ticket, corrections=ticket.corrections, now=server_now
                ),
                "detail_url": (
                    f"/agent/tickets/{ticket.ticket_number}"
                    f"?back={urlencode({'value': f'/agent/queues{back_query}'})[6:]}"
                ),
            }
            for ticket, queue in ticket_rows
        ]

    total_pages = max(1, (total_tickets + page_size - 1) // page_size)
    return templates.TemplateResponse(
        request=request,
        name="queues.html",
        context={
            "queues": queue_data,
            "tickets": ticket_data,
            "selected_queue": active_queue,
            "invalid_queue": invalid_queue,
            "status_filter": valid_status,
            "severity_filter": valid_severity,
            "urgency_filter": valid_urgency,
            "priority_filter": valid_priority,
            "search": normalized_search or "",
            "filter_query": _query_string({"queue": active_queue, **filters}),
            "global_filter_query": _query_string(filters),
            "queue_links": {
                queue["slug"]: _query_string({"queue": queue["slug"], **filters})
                for queue in queue_data
            },
            "page_query": _query_string(
                {"queue": active_queue, **filters, "page_size": page_size}
            ),
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "total_tickets": total_tickets,
        },
    )
