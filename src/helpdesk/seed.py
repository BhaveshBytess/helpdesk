"""Initialize the helpdesk queues and load the canonical synthetic samples."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from scripts.validate_dataset import validate_path

from . import db
from .models import (
    Category,
    IntakeSource,
    Language,
    LanguageForm,
    Message,
    MessageType,
    Queue,
    Script,
    Ticket,
    TicketStatus,
    Urgency,
)
from .sla_persistence import initialize_ticket_sla
from .tickets import service as ticket_service

DEFAULT_QUEUES = (
    ("billing", "Billing"),
    ("technical", "Technical"),
    ("security", "Security"),
    ("account", "Account"),
    ("other", "Other"),
    ("triage", "Triage"),
)
CANONICAL_DATASET = Path(__file__).resolve().parents[2] / "data" / "tickets.jsonl"


class SampleSeedError(RuntimeError):
    """Raised when the sample corpus cannot be loaded safely."""


def initialize_queues(factory: sessionmaker[Session]) -> int:
    """Create missing default queues and return the number inserted."""

    inserted = 0
    with db.session_scope(factory) as session:
        existing = {queue.slug: queue for queue in session.scalars(select(Queue)).all()}
        for slug, name in DEFAULT_QUEUES:
            if slug not in existing:
                session.add(Queue(slug=slug, name=name, is_active=True))
                inserted += 1
    return inserted


def _category_queues(session: Session, categories: Iterable[str]) -> dict[str, Queue]:
    category_values = set(categories)
    queues = {
        queue.slug: queue
        for queue in session.scalars(
            select(Queue).where(Queue.slug.in_(category_values))
        ).all()
    }
    missing_or_inactive = [
        category
        for category in sorted(category_values)
        if category not in queues or not queues[category].is_active
    ]
    if missing_or_inactive:
        raise SampleSeedError(
            "active category queues are required for sample loading: "
            + ", ".join(missing_or_inactive)
        )
    return queues


def _sample_identity(record_id: str) -> tuple[str, str]:
    """Return a synthetic identity reserved for the sample corpus."""

    return (
        f"Synthetic sample customer {record_id}",
        f"{record_id.lower()}@example.com",
    )


def _align_sample_operational_fields(ticket: Ticket) -> None:
    """Keep synthetic operational examples aligned with their urgency label."""

    if ticket.urgency is None:
        return
    ticket.operational_priority = ticket.urgency.value
    ticket.operational_priority_provisional = False
    # Synthetic rows have no response history, so reseeding may repair an old
    # default-priority deadline without extending any real/customer SLA.
    ticket.first_response_deadline = None
    initialize_ticket_sla(ticket)


def load_samples(
    factory: sessionmaker[Session], dataset_path: Path = CANONICAL_DATASET
) -> tuple[int, int]:
    """Load canonical samples atomically, returning (inserted, skipped)."""

    # This is deliberately before schema setup and before any session/transaction.
    records = validate_path(dataset_path, require_distribution=True)
    engine = factory.kw["bind"]
    if engine is None:
        raise SampleSeedError("session factory has no database bind")
    db.create_schema(engine)

    inserted = 0
    skipped = 0
    with db.session_scope(factory) as session:
        queues = _category_queues(
            session, (str(record["category"]) for record in records)
        )
        ids = [str(record["id"]) for record in records]
        existing = {
            ticket.sample_ref: ticket
            for ticket in session.scalars(
                select(Ticket).where(Ticket.sample_ref.in_(ids))
            ).all()
        }
        conflicts = [
            sample_ref
            for sample_ref, ticket in existing.items()
            if ticket.source is not IntakeSource.SAMPLE
        ]
        if conflicts:
            raise SampleSeedError(
                "sample_ref is already used by a non-sample ticket: "
                + ", ".join(sorted(conflicts))
            )

        # SQLite defers the physical transaction until the first write. Start
        # it explicitly before per-ticket savepoints so releasing a savepoint
        # cannot commit a ticket independently of its message.
        session.connection().exec_driver_sql("BEGIN")

        for record in records:
            sample_ref = str(record["id"])
            if sample_ref in existing:
                _align_sample_operational_fields(existing[sample_ref])
                skipped += 1
                continue

            ticket: Ticket | None = None
            for attempt in range(ticket_service.MAX_TICKET_NUMBER_ATTEMPTS):
                number = ticket_service._new_ticket_number()
                urgency = Urgency(str(record["urgency"]))
                candidate = Ticket(
                    ticket_number=number,
                    customer_name=_sample_identity(sample_ref)[0],
                    customer_email=_sample_identity(sample_ref)[1],
                    subject=str(record["subject"]),
                    source=IntakeSource.SAMPLE,
                    sample_ref=sample_ref,
                    queue_id=queues[str(record["category"])].id,
                    status=TicketStatus.OPEN,
                    urgency=urgency,
                    operational_priority=urgency.value,
                    language=Language(str(record["language"])),
                    language_form=LanguageForm(str(record["language_form"])),
                    script=Script(str(record["script"])),
                    category=Category(str(record["category"])),
                )
                try:
                    with session.begin_nested():
                        session.add(candidate)
                        session.flush()
                except IntegrityError:
                    if attempt + 1 == ticket_service.MAX_TICKET_NUMBER_ATTEMPTS:
                        raise SampleSeedError(
                            "could not allocate a unique ticket number after "
                            f"{ticket_service.MAX_TICKET_NUMBER_ATTEMPTS} attempts"
                        ) from None
                    continue
                ticket = candidate
                break

            if ticket is None:
                raise SampleSeedError("sample ticket creation failed")
            _align_sample_operational_fields(ticket)
            session.add(
                Message(
                    ticket_id=ticket.id,
                    message_type=MessageType.CUSTOMER,
                    author=ticket.customer_email,
                    body=str(record["body"]),
                )
            )
            session.flush()
            existing[sample_ref] = ticket
            inserted += 1
    return inserted, skipped


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--samples", action="store_true")
    modes.add_argument("--queues", action="store_true")
    parser.add_argument("--dataset", type=Path, default=CANONICAL_DATASET)
    args = parser.parse_args()

    engine = db.create_db_engine()
    factory = db.create_session_factory(engine)
    try:
        if args.queues:
            db.create_schema(engine)
            print(f"initialized {initialize_queues(factory)} queues")
        else:
            inserted, skipped = load_samples(factory, args.dataset)
            print(f"loaded {inserted} samples; skipped {skipped}")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
