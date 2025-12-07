"""Add dealer_paid_amount column to auto_consulting

Revision ID: e9a23456bcde
Revises: d7f89012abcd
Create Date: 2025-11-30 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e9a23456bcde'
down_revision: Union[str, Sequence[str], None] = 'd7f89012abcd'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add dealer_paid_amount column to auto_consulting table."""
    op.add_column('auto_consulting', sa.Column('dealer_paid_amount', sa.Numeric(20, 2), nullable=True, server_default='0'))


def downgrade() -> None:
    """Remove dealer_paid_amount column from auto_consulting table."""
    op.drop_column('auto_consulting', 'dealer_paid_amount')
