"""Add settled_date column to vehicle_expenses

Revision ID: d7f89012abcd
Revises: c8e12345abcd
Create Date: 2025-11-28 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd7f89012abcd'
down_revision: Union[str, Sequence[str], None] = 'c8e12345abcd'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add settled_date column to vehicle_expenses table."""
    op.add_column('vehicle_expenses', sa.Column('settled_date', sa.Date(), nullable=True))


def downgrade() -> None:
    """Remove settled_date column from vehicle_expenses table."""
    op.drop_column('vehicle_expenses', 'settled_date')
