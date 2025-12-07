"""Add paid_amount column to vehicle_expenses for partial payments

Revision ID: f0b34567cdef
Revises: e9a23456bcde
Create Date: 2025-11-30 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f0b34567cdef'
down_revision: Union[str, Sequence[str], None] = 'e9a23456bcde'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add paid_amount column to vehicle_expenses table for partial payment tracking."""
    op.add_column('vehicle_expenses', sa.Column('paid_amount', sa.Numeric(20, 2), nullable=True, server_default='0'))


def downgrade() -> None:
    """Remove paid_amount column from vehicle_expenses table."""
    op.drop_column('vehicle_expenses', 'paid_amount')
