"""add_dealer_ledger_amount

Revision ID: a1b2c3d4e5f6
Revises: d6cfdcb9bef1
Create Date: 2025-11-30 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a1b2c3d4e5f6'
down_revision: Union[str, Sequence[str], None] = 'f0b34567cdef'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add dealer_ledger_amount column to auto_consulting table."""
    # Add dealer_ledger_amount column to track how much has been recorded in ledger
    op.add_column('auto_consulting', sa.Column('dealer_ledger_amount', sa.Numeric(), nullable=True, server_default='0'))

    # Update existing records: if dealer_paid is True, set dealer_ledger_amount to dealer_amount
    # This ensures existing paid records are properly tracked
    op.execute("""
        UPDATE auto_consulting
        SET dealer_ledger_amount = COALESCE(dealer_amount, 0)
        WHERE dealer_paid = TRUE
    """)


def downgrade() -> None:
    """Remove dealer_ledger_amount column."""
    op.drop_column('auto_consulting', 'dealer_ledger_amount')
