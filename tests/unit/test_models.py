from sqlalchemy import inspect as sa_inspect

from helpdesk.models import (
    Base,
    Correction,
    Message,
    Prediction,
    Ticket,
    TicketStatusEvent,
)


def test_all_d111_tables_are_declared() -> None:
    assert {
        "queues",
        "tickets",
        "messages",
        "predictions",
        "routing_rules",
        "corrections",
        "ticket_status_events",
    } <= set(Base.metadata.tables)


def test_audit_tables_do_not_have_delete_cascade() -> None:
    for table_name in ("messages", "predictions", "corrections"):
        table = Base.metadata.tables[table_name]
        for foreign_key in table.foreign_keys:
            assert (foreign_key.ondelete or "").upper() not in {"CASCADE", "SET NULL"}
    for foreign_key in TicketStatusEvent.__table__.foreign_keys:
        assert (foreign_key.ondelete or "").upper() not in {"CASCADE", "SET NULL"}


def test_expected_indexes_exist() -> None:
    indexes = {
        index.name
        for table in Base.metadata.tables.values()
        for index in sa_inspect(table).indexes
    }
    assert "ix_tickets_queue_id" in indexes
    assert "ix_predictions_ticket_id" in indexes
    assert "ix_ticket_status_events_ticket_created" in indexes


def test_initial_decision_evidence_and_correction_event_fields_exist() -> None:
    ticket_columns = {column.name for column in Ticket.__table__.columns}
    assert {
        "initial_route_queue_id",
        "initial_routing_rule_id",
        "initial_decision_reason_code",
        "initial_decision_reason",
        "automatic_classification_succeeded",
        "security_escalation",
        "security_review_required",
    } <= ticket_columns
    assert "event_type" in {column.name for column in Correction.__table__.columns}
    assert {
        "previous_status",
        "new_status",
        "actor",
        "reason",
    } <= {column.name for column in TicketStatusEvent.__table__.columns}


def test_relationships_are_bidirectional_without_delete_cascade() -> None:
    ticket_mapper = sa_inspect(Ticket)
    assert {"queue", "messages", "predictions", "corrections"} <= set(
        ticket_mapper.relationships.keys()
    )
    assert sa_inspect(Message).relationships["ticket"].back_populates == "messages"
    assert (
        sa_inspect(Prediction).relationships["ticket"].back_populates == "predictions"
    )
    assert (
        sa_inspect(Correction).relationships["ticket"].back_populates == "corrections"
    )
    assert (
        sa_inspect(TicketStatusEvent).relationships["ticket"].back_populates
        == "status_events"
    )

    for relationship_name in (
        "messages",
        "predictions",
        "corrections",
        "status_events",
    ):
        relationship = ticket_mapper.relationships[relationship_name]
        assert relationship.passive_deletes is True
        assert "delete" not in relationship.cascade
        assert "delete-orphan" not in relationship.cascade
