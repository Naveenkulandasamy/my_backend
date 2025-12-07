"""add_deposit_interest_received_column

Revision ID: 1723e8d9c77e
Revises: b4bdabcd7853
Create Date: 2025-09-20 19:36:33.615636

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '1723e8d9c77e'
down_revision: Union[str, Sequence[str], None] = 'b4bdabcd7853'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add deposit_interest_received column to finver.rollup_daily table."""
    # Add the new column to rollup_daily table with NOT NULL and default value
    op.add_column(
        'rollup_daily',
        sa.Column('deposit_interest_received', sa.Integer(), nullable=False, server_default='0'),
        schema='finver'
    )


def downgrade() -> None:
    """Remove deposit_interest_received column from finver.rollup_daily table."""
    op.drop_column('rollup_daily', 'deposit_interest_received', schema='finver')
