"""add first-response SLA and reviewed reply persistence

Revision ID: d3b02_sla_replies
Revises: d3b01_status_events
Create Date: 2026-12-03 09:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from helpdesk.models import UTCDateTime

revision: str = "d3b02_sla_replies"
down_revision: Union[str, Sequence[str], None] = "d3b01_status_events"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add nullable SLA evidence and durable human-reviewed reply state."""
    with op.batch_alter_table("tickets", recreate="always") as batch_op:
        batch_op.add_column(
            sa.Column("first_response_deadline", UTCDateTime(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("first_response_at", UTCDateTime(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("severity_review_deadline", UTCDateTime(), nullable=True)
        )

    op.create_index(
        "ix_tickets_first_response_deadline",
        "tickets",
        ["first_response_deadline"],
        unique=False,
    )

    op.create_table(
        "reply_drafts",
        sa.Column("id", sa.String(length=80), nullable=False),
        sa.Column("ticket_id", sa.Integer(), nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("provider_id", sa.String(length=120), nullable=True),
        sa.Column("model_id", sa.String(length=120), nullable=True),
        sa.Column("provenance", sa.JSON(), nullable=False),
        sa.Column("approved_text", sa.String(), nullable=True),
        sa.Column("failure_code", sa.String(length=80), nullable=True),
        sa.Column("failure_message", sa.String(length=500), nullable=True),
        sa.Column("failure_retryable", sa.Boolean(), nullable=False),
        sa.Column("customer_visible", sa.Boolean(), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["ticket_id"], ["tickets.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_reply_drafts_ticket_id", "reply_drafts", ["ticket_id"], unique=False
    )
    op.create_index("ix_reply_drafts_status", "reply_drafts", ["status"], unique=False)

    op.create_table(
        "reply_draft_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("draft_id", sa.String(length=80), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("actor", sa.String(length=320), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("provider_id", sa.String(length=120), nullable=True),
        sa.Column("model_id", sa.String(length=120), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["draft_id"], ["reply_drafts.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_reply_draft_events_draft_id",
        "reply_draft_events",
        ["draft_id"],
        unique=False,
    )

    with op.batch_alter_table("messages", recreate="always") as batch_op:
        batch_op.add_column(
            sa.Column("reply_draft_id", sa.String(length=80), nullable=True)
        )
        batch_op.add_column(
            sa.Column("provenance", sa.String(length=24), nullable=True)
        )
        batch_op.add_column(
            sa.Column("provider_id", sa.String(length=120), nullable=True)
        )
        batch_op.add_column(sa.Column("model_id", sa.String(length=120), nullable=True))
        batch_op.add_column(
            sa.Column("idempotency_key", sa.String(length=160), nullable=True)
        )
        batch_op.create_foreign_key(
            "fk_messages_reply_draft_id",
            "reply_drafts",
            ["reply_draft_id"],
            ["id"],
        )
        batch_op.create_unique_constraint(
            "uq_messages_idempotency_key", ["idempotency_key"]
        )

    # Existing rows have no response timestamp, but their server-created
    # creation time is sufficient to establish the historical deadline without
    # inventing a reply.  These values match the explicit SLA defaults.
    for priority, seconds in (
        ("urgent", 3600),
        ("high", 14400),
        ("normal", 86400),
        ("low", 172800),
    ):
        op.execute(
            sa.text(
                "UPDATE tickets "
                "SET first_response_deadline = datetime(created_at, :modifier) "
                "WHERE first_response_deadline IS NULL "
                "AND operational_priority = :priority"
            ).bindparams(modifier=f"+{seconds} seconds", priority=priority)
        )
    op.execute(
        sa.text(
            "UPDATE tickets "
            "SET severity_review_deadline = datetime(created_at, '+900 seconds') "
            "WHERE severity_review_deadline IS NULL "
            "AND severity_review_status = 'pending' "
            "AND operational_priority IN ('urgent', 'high')"
        )
    )


def downgrade() -> None:
    """Remove reply workflow and SLA additions."""
    with op.batch_alter_table("messages", recreate="always") as batch_op:
        batch_op.drop_constraint("uq_messages_idempotency_key", type_="unique")
        batch_op.drop_constraint("fk_messages_reply_draft_id", type_="foreignkey")
        batch_op.drop_column("idempotency_key")
        batch_op.drop_column("model_id")
        batch_op.drop_column("provider_id")
        batch_op.drop_column("provenance")
        batch_op.drop_column("reply_draft_id")

    op.drop_index("ix_reply_draft_events_draft_id", table_name="reply_draft_events")
    op.drop_table("reply_draft_events")
    op.drop_index("ix_reply_drafts_status", table_name="reply_drafts")
    op.drop_index("ix_reply_drafts_ticket_id", table_name="reply_drafts")
    op.drop_table("reply_drafts")

    op.drop_index("ix_tickets_first_response_deadline", table_name="tickets")
    with op.batch_alter_table("tickets", recreate="always") as batch_op:
        batch_op.drop_column("severity_review_deadline")
        batch_op.drop_column("first_response_at")
        batch_op.drop_column("first_response_deadline")
