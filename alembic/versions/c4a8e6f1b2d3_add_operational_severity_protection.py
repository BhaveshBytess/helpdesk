"""add operational severity protection

Revision ID: c4a8e6f1b2d3
Revises: 7f1c2e8a4b6d
Create Date: 2026-12-02 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4a8e6f1b2d3"
down_revision: Union[str, Sequence[str], None] = "7f1c2e8a4b6d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add additive operational-priority and review state."""
    with op.batch_alter_table("tickets", recreate="always") as batch_op:
        batch_op.add_column(
            sa.Column(
                "operational_priority",
                sa.String(length=16),
                nullable=False,
                server_default="normal",
            )
        )
        batch_op.add_column(
            sa.Column(
                "operational_priority_provisional",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
        batch_op.add_column(
            sa.Column(
                "severity_review_status",
                sa.String(length=20),
                nullable=False,
                server_default="not_required",
            )
        )
    # Preserve the operational urgency already stored on tickets created
    # before this migration.  The new server default is only appropriate for
    # records with no historical urgency; it must not downgrade existing
    # urgent/high records before the later SLA migration derives deadlines.
    op.execute(
        sa.text(
            """
            UPDATE tickets
            SET operational_priority = CASE urgency
                WHEN 'low' THEN 'low'
                WHEN 'normal' THEN 'normal'
                WHEN 'high' THEN 'high'
                WHEN 'urgent' THEN 'urgent'
                ELSE 'normal'
            END
            """
        )
    )
    with op.batch_alter_table("predictions", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("urgency_scores", sa.JSON(), nullable=True))
    op.create_index(
        "ix_tickets_severity_review_status",
        "tickets",
        ["severity_review_status"],
        unique=False,
    )
    op.create_index(
        "ix_tickets_operational_priority",
        "tickets",
        ["operational_priority"],
        unique=False,
    )


def downgrade() -> None:
    """Remove operational severity protection fields."""
    op.drop_index("ix_tickets_operational_priority", table_name="tickets")
    op.drop_index("ix_tickets_severity_review_status", table_name="tickets")
    with op.batch_alter_table("tickets", recreate="always") as batch_op:
        batch_op.drop_column("severity_review_status")
        batch_op.drop_column("operational_priority_provisional")
        batch_op.drop_column("operational_priority")
    with op.batch_alter_table("predictions", recreate="always") as batch_op:
        batch_op.drop_column("urgency_scores")
