"""Add paid_amount and ledger_amount fields to consulting_broker_commissions

Revision ID: g4h5i6j7k8l9
Revises: c3d4e5f6g7h8
Create Date: 2024-12-04

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'g4h5i6j7k8l9'
down_revision = 'c3d4e5f6g7h8'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Add paid_amount column to track partial payments
    op.add_column('consulting_broker_commissions', sa.Column('paid_amount', sa.Integer(), nullable=False, server_default='0'))
    # Add ledger_amount column to track amount recorded in ledger (prevents duplicates)
    op.add_column('consulting_broker_commissions', sa.Column('ledger_amount', sa.Integer(), nullable=False, server_default='0'))


def downgrade() -> None:
    op.drop_column('consulting_broker_commissions', 'ledger_amount')
    op.drop_column('consulting_broker_commissions', 'paid_amount')
