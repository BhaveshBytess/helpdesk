"""Human-reviewed reply draft and manual reply routes."""

from __future__ import annotations

import secrets
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload, sessionmaker
from starlette.responses import Response

from ..auth.actors import request_actor
from ..models import Ticket
from ..reply_persistence import SqlAlchemyReplyDraftStore
from ..reply_runtime import build_reply_request, configured_reply_provider
from ..reply_workflow import (
    ApprovalRequired,
    DuplicateReply,
    ReplyWorkflow,
    ReplyWorkflowError,
)
from ..request_security import csrf_protect
from ..security import RedirectTargetError, validate_local_redirect
from ..web import get_session_factory, templates
from .corrections import _ticket_context

router = APIRouter()


def _workflow(
    factory: sessionmaker[Session],
    provider: object | None,
    actor: str = "development-actor",
) -> ReplyWorkflow:
    store = SqlAlchemyReplyDraftStore(factory, actor=actor)
    return ReplyWorkflow(store, provider=provider, transport=store)


def _ticket(factory: sessionmaker[Session], ticket_number: str) -> Ticket:
    with factory() as session:
        ticket = session.scalar(
            select(Ticket)
            .options(
                joinedload(Ticket.queue),
                selectinload(Ticket.messages),
                selectinload(Ticket.reply_drafts),
            )
            .where(Ticket.ticket_number == ticket_number)
        )
        if ticket is None:
            raise HTTPException(status_code=404, detail="Ticket not found")
        session.expunge(ticket)
        return ticket


def _ticket_by_id(factory: sessionmaker[Session], ticket_id: int) -> Ticket:
    with factory() as session:
        ticket = session.scalar(
            select(Ticket)
            .options(
                joinedload(Ticket.queue),
                selectinload(Ticket.messages),
                selectinload(Ticket.reply_drafts),
            )
            .where(Ticket.id == ticket_id)
        )
        if ticket is None:
            raise HTTPException(status_code=404, detail="Ticket not found")
        session.expunge(ticket)
        return ticket


def _redirect(ticket_number: str, back: str | None) -> Response:
    location = f"/agent/tickets/{ticket_number}"
    if back:
        try:
            safe_back = validate_local_redirect(
                back, allowed_prefixes=("/agent/queues",)
            )
        except RedirectTargetError:
            safe_back = None
        if safe_back:
            location = f"{location}?{urlencode({'back': safe_back})}"
    return Response(
        status_code=status.HTTP_303_SEE_OTHER, headers={"Location": location}
    )


def _render_error(
    request: Request,
    factory: sessionmaker[Session],
    ticket_number: str,
    message: str,
    *,
    back: str | None = None,
    status_code: int = status.HTTP_422_UNPROCESSABLE_CONTENT,
) -> Response:
    with factory() as session:
        context = _ticket_context(
            session, request, ticket_number, back=back, reply_error=message
        )
    return templates.TemplateResponse(
        request=request,
        name="ticket_detail.html",
        context=context,
        status_code=status_code,
    )


@router.post("/agent/tickets/{ticket_number}/reply-drafts")
def generate_reply_draft(
    request: Request,
    ticket_number: str,
    back: Annotated[str | None, Form()] = None,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    actor = request_actor(request, allow_development=True)
    ticket = _ticket(session_factory, ticket_number)
    provider, unavailable = configured_reply_provider()
    if provider is None:
        return _render_error(
            request,
            session_factory,
            ticket_number,
            f"AI draft generation unavailable: {unavailable}",
            back=back,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    workflow = _workflow(session_factory, provider, actor)
    try:
        workflow.generate(
            draft_id=f"draft-{secrets.token_urlsafe(18)}",
            ticket_id=ticket.id,
            request=build_reply_request(ticket),
        )
    except ReplyWorkflowError as exc:
        return _render_error(
            request, session_factory, ticket_number, str(exc), back=back
        )
    return _redirect(ticket_number, back)


@router.post("/agent/tickets/{ticket_number}/manual-reply")
def create_manual_reply(
    request: Request,
    ticket_number: str,
    body: Annotated[str, Form()],
    back: Annotated[str | None, Form()] = None,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    actor = request_actor(request, allow_development=True)
    ticket = _ticket(session_factory, ticket_number)
    try:
        _workflow(session_factory, None, actor).manual_reply(
            draft_id=f"manual-{secrets.token_urlsafe(18)}",
            ticket_id=ticket.id,
            text=body,
        )
    except ReplyWorkflowError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    return _redirect(ticket_number, back)


def _draft_ticket(
    factory: sessionmaker[Session], draft_id: str, actor: str = "development-actor"
) -> tuple[ReplyWorkflow, object]:
    workflow = _workflow(factory, None, actor)
    draft = workflow.store.get(draft_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="Reply draft not found")
    return workflow, draft


@router.post("/agent/reply-drafts/{draft_id}/regenerate")
def regenerate_reply_draft(
    request: Request,
    draft_id: str,
    back: Annotated[str | None, Form()] = None,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    actor = request_actor(request, allow_development=True)
    workflow, draft = _draft_ticket(session_factory, draft_id, actor)
    ticket = _ticket_by_id(session_factory, draft.ticket_id)
    provider, unavailable = configured_reply_provider()
    if provider is None:
        return _render_error(
            request,
            session_factory,
            ticket.ticket_number,
            f"AI draft generation unavailable: {unavailable}",
            back=back,
        )
    workflow = _workflow(session_factory, provider, actor)
    try:
        workflow.regenerate(draft_id, build_reply_request(ticket))
    except ReplyWorkflowError as exc:
        return _render_error(
            request,
            session_factory,
            ticket.ticket_number,
            str(exc),
            back=back,
        )
    return _redirect(ticket.ticket_number, back)


@router.post("/agent/reply-drafts/{draft_id}/edit")
def edit_reply_draft(
    request: Request,
    draft_id: str,
    body: Annotated[str, Form()],
    back: Annotated[str | None, Form()] = None,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    workflow, draft = _draft_ticket(
        session_factory,
        draft_id,
        request_actor(request, allow_development=True),
    )
    try:
        workflow.edit(draft_id, body)
    except ReplyWorkflowError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    ticket = _ticket_by_id(session_factory, draft.ticket_id)
    return _redirect(ticket.ticket_number, back)


@router.post("/agent/reply-drafts/{draft_id}/discard")
def discard_reply_draft(
    request: Request,
    draft_id: str,
    back: Annotated[str | None, Form()] = None,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    workflow, draft = _draft_ticket(
        session_factory,
        draft_id,
        request_actor(request, allow_development=True),
    )
    try:
        workflow.discard(draft_id)
    except ReplyWorkflowError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    ticket = _ticket_by_id(session_factory, draft.ticket_id)
    return _redirect(ticket.ticket_number, back)


@router.post("/agent/reply-drafts/{draft_id}/approve")
def approve_reply_draft(
    request: Request,
    draft_id: str,
    back: Annotated[str | None, Form()] = None,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    workflow, draft = _draft_ticket(
        session_factory,
        draft_id,
        request_actor(request, allow_development=True),
    )
    try:
        workflow.approve(draft_id)
    except ReplyWorkflowError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    ticket = _ticket_by_id(session_factory, draft.ticket_id)
    return _redirect(ticket.ticket_number, back)


@router.post("/agent/reply-drafts/{draft_id}/send")
def send_reply_draft(
    request: Request,
    draft_id: str,
    back: Annotated[str | None, Form()] = None,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    workflow, draft = _draft_ticket(
        session_factory,
        draft_id,
        request_actor(request, allow_development=True),
    )
    try:
        workflow.send(draft_id)
    except (
        ApprovalRequired,
        DuplicateReply,
        ReplyWorkflowError,
        IntegrityError,
    ) as exc:
        return _render_error(
            request,
            session_factory,
            _ticket_by_id(session_factory, draft.ticket_id).ticket_number,
            str(exc),
            back=back,
        )
    ticket = _ticket_by_id(session_factory, draft.ticket_id)
    return _redirect(ticket.ticket_number, back)
