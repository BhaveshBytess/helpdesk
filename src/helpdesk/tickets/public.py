"""Public, server-rendered ticket intake."""

import hashlib
import hmac
import os
import secrets
from collections.abc import Mapping

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ..classification.service import default_classifier
from ..models import IntakeSource, Message, MessageType, Ticket
from ..request_security import _secure_cookie, csrf_protect
from ..web import get_session_factory, templates
from .service import TicketCreateInput, TriageQueueUnavailableError, create_ticket

router = APIRouter()

_FIELD_NAMES = ("name", "email", "subject", "body")
_SERVICE_ERRORS = (TriageQueueUnavailableError, RuntimeError, SQLAlchemyError)
_RECEIPT_COOKIE = "helpdesk_receipt"
_INTAKE_TOKEN_SECRET = secrets.token_bytes(32)
_INTAKE_TOKEN_PURPOSE = b"helpdesk-public-intake:"


def _token_secret() -> bytes:
    configured = os.getenv("HELPDESK_CSRF_SECRET")
    return configured.encode("utf-8") if configured else _INTAKE_TOKEN_SECRET


def _issue_submission_token() -> str:
    nonce = secrets.token_urlsafe(32)
    signature = hmac.new(
        _token_secret(), _INTAKE_TOKEN_PURPOSE + nonce.encode("ascii"), hashlib.sha256
    ).hexdigest()
    return f"{nonce}.{signature}"


def _is_submission_token(value: str) -> bool:
    try:
        nonce, signature = value.rsplit(".", 1)
        nonce_bytes = nonce.encode("ascii")
    except ValueError:
        return False
    except UnicodeEncodeError:
        return False
    if not nonce or not signature:
        return False
    expected = hmac.new(
        _token_secret(), _INTAKE_TOKEN_PURPOSE + nonce_bytes, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(signature, expected)


def _receipt_ticket_number(receipt: str | None) -> str | None:
    if receipt is None or not _is_submission_token(receipt):
        return None
    with get_session_factory()() as session:
        message = session.scalar(
            select(Message).where(
                Message.idempotency_key == receipt,
                Message.message_type == MessageType.CUSTOMER,
            )
        )
        if message is None:
            return None
        ticket = session.get(Ticket, message.ticket_id)
        return ticket.ticket_number if ticket is not None else None


def _form_context(
    request: Request,
    *,
    values: Mapping[str, str] | None = None,
    errors: Mapping[str, str] | None = None,
    persistence_error: str | None = None,
    submission_token: str = "",
) -> dict[str, object]:
    return {
        "request": request,
        "values": {field: (values or {}).get(field, "") for field in _FIELD_NAMES},
        "errors": errors or {},
        "persistence_error": persistence_error,
        "submission_token": submission_token,
    }


def _validation_errors(exc: ValidationError) -> dict[str, str]:
    errors: dict[str, str] = {}
    field_names = {
        "customer_name": "name",
        "customer_email": "email",
        "subject": "subject",
        "body": "body",
    }
    for error in exc.errors():
        location = error.get("loc", ())
        field = field_names.get(location[0]) if location else None
        if field is not None and field not in errors:
            errors[field] = str(error.get("msg", "Invalid value."))
    return errors


@router.get("/")
def intake_form(request: Request, ticket_number: str | None = None):
    context = _form_context(
        request,
        submission_token=_issue_submission_token(),
    )
    if ticket_number is not None:
        try:
            receipt_number = _receipt_ticket_number(
                request.cookies.get(_RECEIPT_COOKIE)
            )
        except SQLAlchemyError:
            receipt_number = None
        if receipt_number == ticket_number:
            context["ticket_number"] = ticket_number
    return templates.TemplateResponse(
        request=request,
        name="intake.html",
        context=context,
        status_code=status.HTTP_200_OK,
    )


@router.post("/tickets")
def submit_ticket(
    request: Request,
    name: str = Form(""),
    email: str = Form(""),
    subject: str = Form(""),
    body: str = Form(""),
    submission_token: str = Form(""),
    _: None = Depends(csrf_protect),
):
    if not submission_token:
        submission_token = _issue_submission_token()
    elif not _is_submission_token(submission_token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid submission token",
        )
    values = {"name": name, "email": email, "subject": subject, "body": body}
    try:
        intake = TicketCreateInput.model_validate(
            {
                "customer_name": name,
                "customer_email": email,
                "subject": subject,
                "body": body,
                "source": IntakeSource.WEB,
            }
        )
    except ValidationError as exc:
        return templates.TemplateResponse(
            request=request,
            name="intake.html",
            context=_form_context(
                request,
                values=values,
                errors=_validation_errors(exc),
                submission_token=submission_token,
            ),
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )

    try:
        result = create_ticket(
            get_session_factory(),
            intake,
            classifier=default_classifier(),
            idempotency_key=submission_token,
        )
    except _SERVICE_ERRORS:
        return templates.TemplateResponse(
            request=request,
            name="intake.html",
            context=_form_context(
                request,
                values=values,
                persistence_error=(
                    "We couldn't submit your request right now. Please try again later."
                ),
                submission_token=submission_token,
            ),
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    response = RedirectResponse(
        url=f"/?ticket_number={result.ticket_number}",
        status_code=status.HTTP_303_SEE_OTHER,
    )
    response.set_cookie(
        _RECEIPT_COOKIE,
        submission_token,
        max_age=3600,
        httponly=True,
        samesite="lax",
        path="/",
        secure=_secure_cookie(request),
    )
    return response
