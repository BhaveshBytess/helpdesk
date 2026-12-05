"""align persisted synthetic sample priority and response deadlines

Revision ID: d4b03_qa02_sample_priority
Revises: d4b02_application_settings
Create Date: 2026-12-03 16:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "d4b03_qa02_sample_priority"
down_revision: Union[str, Sequence[str], None] = "d4b02_application_settings"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Normalize only reserved synthetic samples; leave customer data intact."""
    op.execute(
        sa.text(
            """
            UPDATE tickets
            SET operational_priority = CASE urgency
                    WHEN 'low' THEN 'low'
                    WHEN 'normal' THEN 'normal'
                    WHEN 'high' THEN 'high'
                    WHEN 'urgent' THEN 'urgent'
                    ELSE operational_priority
                END,
                operational_priority_provisional = 0,
                first_response_deadline = CASE urgency
                    WHEN 'low' THEN datetime(created_at, '+172800 seconds')
                    WHEN 'normal' THEN datetime(created_at, '+86400 seconds')
                    WHEN 'high' THEN datetime(created_at, '+14400 seconds')
                    WHEN 'urgent' THEN datetime(created_at, '+3600 seconds')
                    ELSE first_response_deadline
                END
            WHERE source = 'sample'
              AND sample_ref IS NOT NULL
              AND urgency IN ('low', 'normal', 'high', 'urgent')
            """
        )
    )


def downgrade() -> None:
    """Keep normalized synthetic evidence; the previous fixture state was invalid."""
