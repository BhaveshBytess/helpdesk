"""Ticket intake contracts and creation service."""

from .service import (
    TicketCreateInput,
    TicketCreationResult,
    TicketCreationService,
    TriageQueueUnavailableError,
    create_ticket,
)

__all__ = [
    "TicketCreateInput",
    "TicketCreationResult",
    "TicketCreationService",
    "TriageQueueUnavailableError",
    "create_ticket",
]
