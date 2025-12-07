"""add_expense_ledger_recorded

Revision ID: b2c3d4e5f6g7
Revises: a1b2c3d4e5f6
Create Date: 2025-11-30 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b2c3d4e5f6g7'
down_revision: Union[str, Sequence[str], None] = 'a1b2c3d4e5f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add ledger_recorded column to vehicle_expenses table."""
    # Add ledger_recorded column to track if expense has been recorded in ledger
    op.add_column('vehicle_expenses', sa.Column('ledger_recorded', sa.Boolean(), nullable=True, server_default='0'))


def downgrade() -> None:
    """Remove ledger_recorded column."""
    op.drop_column('vehicle_expenses', 'ledger_recorded')
