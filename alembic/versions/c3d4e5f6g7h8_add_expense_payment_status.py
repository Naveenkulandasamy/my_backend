"""Add payment_status column to vehicle_expenses table

Revision ID: c3d4e5f6g7h8
Revises: b2c3d4e5f6g7
Create Date: 2024-11-30

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c3d4e5f6g7h8'
down_revision: Union[str, Sequence[str], None] = 'b2c3d4e5f6g7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add payment_status column to vehicle_expenses table."""
    op.add_column('vehicle_expenses', sa.Column('payment_status', sa.String(16), nullable=True, server_default='unpaid'))


def downgrade() -> None:
    """Remove payment_status column."""
    op.drop_column('vehicle_expenses', 'payment_status')
