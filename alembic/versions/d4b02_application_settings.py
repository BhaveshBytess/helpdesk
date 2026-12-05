"""add persisted administrator application settings

Revision ID: d4b02_application_settings
Revises: d4b01_auth_security
Create Date: 2026-12-02 17:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from helpdesk.models import UTCDateTime

revision: str = "d4b02_application_settings"
down_revision: Union[str, Sequence[str], None] = "d4b01_auth_security"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "application_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("values", sa.JSON(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.Column("updated_by", sa.String(length=320), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("application_settings")
