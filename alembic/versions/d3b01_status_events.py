"""add atomic ticket status event history

Revision ID: d3b01_status_events
Revises: c4a8e6f1b2d3
Create Date: 2026-12-02 14:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from helpdesk.models import UTCDateTime

revision: str = "d3b01_status_events"
down_revision: Union[str, Sequence[str], None] = "c4a8e6f1b2d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _status_enum() -> sa.Enum:
    return sa.Enum(
        "open",
        "pending",
        "resolved",
        "closed",
        name="ticketstatus",
        native_enum=False,
        create_constraint=True,
    )


def upgrade() -> None:
    op.create_table(
        "ticket_status_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("ticket_id", sa.Integer(), nullable=False),
        sa.Column("previous_status", _status_enum(), nullable=False),
        sa.Column("new_status", _status_enum(), nullable=False),
        sa.Column("actor", sa.String(length=320), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["ticket_id"], ["tickets.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ticket_status_events_ticket_created",
        "ticket_status_events",
        ["ticket_id", "created_at", "id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_ticket_status_events_ticket_created",
        table_name="ticket_status_events",
    )
    op.drop_table("ticket_status_events")
