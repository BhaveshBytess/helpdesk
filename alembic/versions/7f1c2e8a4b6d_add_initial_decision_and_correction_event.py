"""add initial decision evidence and correction event type

Revision ID: 7f1c2e8a4b6d
Revises: fde22b116636
Create Date: 2026-12-01 16:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7f1c2e8a4b6d"
down_revision: Union[str, Sequence[str], None] = "fde22b116636"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("tickets", recreate="always") as batch_op:
        batch_op.add_column(
            sa.Column(
                "initial_route_queue_id",
                sa.Integer(),
                sa.ForeignKey("queues.id", name="fk_tickets_initial_route_queue"),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column(
                "initial_routing_rule_id",
                sa.Integer(),
                sa.ForeignKey(
                    "routing_rules.id", name="fk_tickets_initial_routing_rule"
                ),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column(
                "initial_decision_reason_code", sa.String(length=80), nullable=True
            )
        )
        batch_op.add_column(
            sa.Column("initial_decision_reason", sa.String(length=500), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "automatic_classification_succeeded",
                sa.Boolean(),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column("security_escalation", sa.Boolean(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("security_review_required", sa.Boolean(), nullable=True)
        )
    with op.batch_alter_table("corrections", recreate="always") as batch_op:
        batch_op.add_column(
            sa.Column(
                "event_type",
                sa.String(length=40),
                nullable=False,
                server_default="classification",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("corrections", recreate="always") as batch_op:
        batch_op.drop_column("event_type")
    with op.batch_alter_table("tickets", recreate="always") as batch_op:
        batch_op.drop_column("security_review_required")
        batch_op.drop_column("security_escalation")
        batch_op.drop_column("automatic_classification_succeeded")
        batch_op.drop_column("initial_decision_reason")
        batch_op.drop_column("initial_decision_reason_code")
        batch_op.drop_column("initial_routing_rule_id")
        batch_op.drop_column("initial_route_queue_id")
