"""Agent status lifecycle endpoint."""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from sqlalchemy.orm import Session, sessionmaker
from starlette.responses import Response

from ..auth.actors import request_actor
from ..request_security import csrf_protect
from ..security import RedirectTargetError, validate_local_redirect
from ..status import (
    StatusTransitionError,
    change_ticket_status,
)
from ..web import get_session_factory

router = APIRouter()


@router.post("/agent/tickets/{ticket_number}/status")
def submit_status(
    request: Request,
    ticket_number: str,
    requested_status: Annotated[str, Form(alias="status")],
    reason: Annotated[str, Form()],
    reopen: Annotated[bool, Form()] = False,
    back: Annotated[str | None, Form()] = None,
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    _: None = Depends(csrf_protect),
) -> Response:
    try:
        change_ticket_status(
            session_factory,
            ticket_number,
            requested_status,
            reason=reason,
            actor=request_actor(request, allow_development=True),
            reopen=reopen,
        )
    except StatusTransitionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    location = f"/agent/tickets/{ticket_number}"
    if back:
        try:
            safe_back = validate_local_redirect(
                back, allowed_prefixes=("/agent/queues",)
            )
        except RedirectTargetError:
            safe_back = None
        if safe_back:
            location = f"{location}?back={safe_back}"
    return Response(
        status_code=status.HTTP_303_SEE_OTHER, headers={"Location": location}
    )
