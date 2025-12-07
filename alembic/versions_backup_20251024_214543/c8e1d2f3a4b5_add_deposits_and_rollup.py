"""add deposits and rollup columns

Revision ID: c8e1d2f3a4b5
Revises: 75e6c0dfc989
Create Date: 2025-09-16 00:25:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c8e1d2f3a4b5'
down_revision: Union[str, Sequence[str], None] = '75e6c0dfc989'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema: add rollup columns and deposit tables."""
    # RollupDaily: add deposit and deposit_interest columns (defaults to 0)
    op.add_column('rollup_daily', sa.Column('deposit', sa.Integer(), nullable=True, server_default='0'))
    op.add_column('rollup_daily', sa.Column('deposit_interest', sa.Integer(), nullable=True, server_default='0'))

    # Create deposits table
    op.create_table(
        'deposits',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column('finance_id', sa.Integer(), nullable=False, index=True),
        sa.Column('dp_name', sa.String(length=120), nullable=False),
        sa.Column('kind', sa.String(length=10), nullable=False),  # 'get' | 'give'
        sa.Column('amount', sa.Integer(), nullable=False),
        sa.Column('start_date', sa.Date(), nullable=False),
        sa.Column('frequency', sa.String(length=10), nullable=False, server_default='monthly'),
        sa.Column('status', sa.Enum('active', 'closed', name='depositstatus'), nullable=False, server_default='active'),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('last_interest_date', sa.Date(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index(op.f('ix_deposits_finance_id'), 'deposits', ['finance_id'], unique=False)
    op.create_index(op.f('ix_deposits_start_date'), 'deposits', ['start_date'], unique=False)

    # Create deposit_interest table
    op.create_table(
        'deposit_interest',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column('deposit_id', sa.Integer(), sa.ForeignKey('deposits.id', ondelete='CASCADE'), nullable=False),
        sa.Column('finance_id', sa.Integer(), nullable=False),
        sa.Column('amount', sa.Integer(), nullable=False),
        sa.Column('txn_date', sa.Date(), nullable=False),
        sa.Column('pay_mode', sa.Enum('cash', 'online', 'cheque', name='paymode'), nullable=False),
        sa.Column('note', sa.Text(), nullable=True),
    )
    op.create_index(op.f('ix_deposit_interest_deposit_id'), 'deposit_interest', ['deposit_id'], unique=False)
    op.create_index(op.f('ix_deposit_interest_finance_id'), 'deposit_interest', ['finance_id'], unique=False)
    op.create_index(op.f('ix_deposit_interest_txn_date'), 'deposit_interest', ['txn_date'], unique=False)


def downgrade() -> None:
    """Downgrade schema: drop deposit tables and rollup columns."""
    # Drop interest table first due to FK
    op.drop_index(op.f('ix_deposit_interest_txn_date'), table_name='deposit_interest')
    op.drop_index(op.f('ix_deposit_interest_finance_id'), table_name='deposit_interest')
    op.drop_index(op.f('ix_deposit_interest_deposit_id'), table_name='deposit_interest')
    op.drop_table('deposit_interest')

    # Drop deposits
    op.drop_index(op.f('ix_deposits_start_date'), table_name='deposits')
    op.drop_index(op.f('ix_deposits_finance_id'), table_name='deposits')
    op.drop_table('deposits')

    # Remove rollup columns
    op.drop_column('rollup_daily', 'deposit_interest')
    op.drop_column('rollup_daily', 'deposit')

