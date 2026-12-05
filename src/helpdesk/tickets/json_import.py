"""JSON email import API route."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, EmailStr, ValidationError
from sqlalchemy.orm import Session, sessionmaker

from ..classification.service import default_classifier
from ..models import IntakeSource
from ..request_security import csrf_protect
from ..web import get_session_factory
from .service import TicketCreateInput, TicketCreationService

router = APIRouter()


class EmailImportRequest(BaseModel):
    """The exact fields accepted by the email JSON import boundary."""

    model_config = ConfigDict(extra="forbid")

    from_name: str
    from_email: EmailStr
    subject: str
    body: str


def get_ticket_creation_service(
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
) -> TicketCreationService:
    """Provide the shared ticket creation service to the route."""

    return TicketCreationService(session_factory, classifier=default_classifier())


@router.post("/api/import/email", status_code=status.HTTP_201_CREATED)
def import_email(
    request: EmailImportRequest,
    service: Annotated[TicketCreationService, Depends(get_ticket_creation_service)],
    _: None = Depends(csrf_protect),
) -> dict[str, str]:
    """Import one email as a ticket."""

    try:
        intake = TicketCreateInput(
            customer_name=request.from_name,
            customer_email=request.from_email,
            subject=request.subject,
            body=request.body,
            source=IntakeSource.JSON_IMPORT,
        )
        result = service.create(intake)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=exc.errors(),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ticket import is temporarily unavailable",
        ) from exc
    return {"ticket_number": result.ticket_number}
