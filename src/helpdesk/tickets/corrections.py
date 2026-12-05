"""Agent ticket detail and human-correction routes."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload, sessionmaker
from starlette.responses import Response

from ..auth.actors import request_actor
from ..corrections import (
    CorrectionError,
    CorrectionService,
    severity_review_available,
)
from ..internal_notes import InternalNoteError, add_internal_note
from ..models import (
    Category,
    Language,
    LanguageForm,
    Queue,
    Ticket,
    TicketStatus,
    Urgency,
)
from ..request_security import csrf_protect
from ..routing_review import routing_review_context
from ..security import RedirectTargetError, validate_local_redirect
from ..sla_persistence import sla_context
from ..web import get_session_factory, templates

router = APIRouter()


def _enum_values(enum_type: type[object]) -> list[str]:
    return [str(member.value) for member in enum_type]  # type: ignore[attr-defined]


def _ticket_context(
    session: Session,
    request: Request,
    ticket_number: str,
    *,
    back: str | None = None,
    note_error: str | None = None,
    note_body: str = "",
    reply_error: str | None = None,
) -> dict[str, object]:
    ticket = session.scalar(
        select(Ticket)
        .options(
            joinedload(Ticket.queue),
            selectinload(Ticket.messages),
            selectinload(Ticket.corrections),
            selectinload(Ticket.predictions),
            selectinload(Ticket.status_events),
            selectinload(Ticket.reply_drafts),
        )
        .where(Ticket.ticket_number == ticket_number)
    )
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    queues = session.scalars(
        select(Queue).where(Queue.is_active).order_by(Queue.name)
    ).all()
    history = sorted(ticket.corrections, key=lambda event: (event.created_at, event.id))
    status_history = sorted(
        ticket.status_events, key=lambda event: (event.created_at, event.id)
    )
    reply_drafts = sorted(
        ticket.reply_drafts,
        key=lambda draft: (draft.created_at, draft.id),
        reverse=True,
    )
    thread = sorted(
        ticket.messages, key=lambda message: (message.created_at, message.id)
    )
    try:
        back_url = (
            validate_local_redirect(back, allowed_prefixes=("/agent/queues",))
            if back
            else "/agent/queues"
        )
    except RedirectTargetError:
        back_url = "/agent/queues"
    prediction = (
        sorted(ticket.predictions, key=lambda item: (item.created_at, item.id))[0]
        if ticket.predictions
        else None
    )
    return {
        "request": request,
        "ticket": ticket,
        "prediction": prediction,
        "thread": thread,
        "queues": queues,
        "corrections": history,
        "status_history": status_history,
        "back_url": back_url,
        "note_error": note_error,
        "note_body": note_body,
        "reply_error": reply_error,
        "reply_drafts": reply_drafts,
        "sla": sla_context(ticket),
        "routing_review": routing_review_context(ticket, corrections=history),
        "severity_review_available": severity_review_available(session, ticket),
        "languages": _enum_values(Language),
        "language_forms": _enum_values(LanguageForm),
        "categories": _enum_values(Category),
        "urgencies": _enum_values(Urgency),
        "statuses": _enum_values(TicketStatus),
    }


@router.get("/agent/tickets/{ticket_number}", name="agent-ticket-detail")
def ticket_detail(
    request: Request,
    ticket_number: str,
    back: str | None = None,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
) -> Response:
    with session_factory() as session:
        context = _ticket_context(session, request, ticket_number, back=back)
    return templates.TemplateResponse(
        request=request, name="ticket_detail.html", context=context
    )


@router.post("/agent/tickets/{ticket_number}/notes")
def submit_internal_note(
    request: Request,
    ticket_number: str,
    body: Annotated[str, Form()] = "",
    back: Annotated[str | None, Form()] = None,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    try:
        add_internal_note(
            session_factory,
            ticket_number,
            body,
            actor=request_actor(request, allow_development=True),
        )
    except InternalNoteError as exc:
        with session_factory() as session:
            context = _ticket_context(
                session,
                request,
                ticket_number,
                back=back,
                note_error=str(exc),
                note_body=body,
            )
        return templates.TemplateResponse(
            request=request,
            name="ticket_detail.html",
            context=context,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    redirect_url = f"/agent/tickets/{ticket_number}"
    if back and back.startswith("/agent/queues"):
        redirect_url = f"{redirect_url}?{urlencode({'back': back})}"
    return Response(
        status_code=status.HTTP_303_SEE_OTHER,
        headers={"Location": redirect_url},
    )


@router.post("/agent/tickets/{ticket_number}/corrections")
def submit_correction(
    request: Request,
    ticket_number: str,
    reason: Annotated[str, Form()],
    language: Annotated[str | None, Form()] = None,
    language_form: Annotated[str | None, Form()] = None,
    category: Annotated[str | None, Form()] = None,
    urgency: Annotated[str | None, Form()] = None,
    destination_queue: Annotated[str | None, Form()] = None,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    try:
        CorrectionService(session_factory).correct(
            ticket_number,
            reason=reason,
            language=language or None,
            language_form=language_form or None,
            category=category or None,
            urgency=urgency or None,
            destination_queue=destination_queue or None,
            actor=request_actor(request, allow_development=True),
        )
    except CorrectionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    return Response(
        status_code=status.HTTP_303_SEE_OTHER,
        headers={"Location": f"/agent/tickets/{ticket_number}"},
    )


@router.post("/agent/tickets/{ticket_number}/severity-review")
def submit_severity_review(
    request: Request,
    ticket_number: str,
    reason: Annotated[str, Form()],
    urgency: Annotated[str | None, Form()] = None,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    try:
        CorrectionService(session_factory).review_severity(
            ticket_number,
            reason=reason,
            urgency=urgency or None,
            actor=request_actor(request, allow_development=True),
        )
    except CorrectionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    return Response(
        status_code=status.HTTP_303_SEE_OTHER,
        headers={"Location": f"/agent/tickets/{ticket_number}"},
    )


@router.post("/agent/tickets/{ticket_number}/routing-review")
def submit_routing_review(
    request: Request,
    ticket_number: str,
    reason: Annotated[str, Form()],
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    try:
        CorrectionService(session_factory).confirm_routing(
            ticket_number,
            reason=reason,
            actor=request_actor(request, allow_development=True),
        )
    except CorrectionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    return Response(
        status_code=status.HTTP_303_SEE_OTHER,
        headers={"Location": f"/agent/tickets/{ticket_number}"},
    )
