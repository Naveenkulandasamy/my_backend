"""Add consulting dealers, workshops, brokers tables

Revision ID: c8e12345abcd
Revises: abb7198157d5
Create Date: 2025-11-27 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c8e12345abcd'
down_revision: Union[str, Sequence[str], None] = 'abb7198157d5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Create consulting_dealers table
    op.create_table(
        'consulting_dealers',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('finance_id', sa.Integer(), nullable=False),
        sa.Column('dealer_name', sa.String(120), nullable=False),
        sa.Column('mobile_number', sa.String(15), nullable=True),
        sa.Column('location', sa.String(200), nullable=True),
        sa.Column('photo_id', sa.Integer(), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.ForeignKeyConstraint(['photo_id'], ['documents.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('idx_consulting_dealer_finance', 'consulting_dealers', ['finance_id'], unique=False)

    # Create consulting_workshops table
    op.create_table(
        'consulting_workshops',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('finance_id', sa.Integer(), nullable=False),
        sa.Column('workshop_name', sa.String(120), nullable=False),
        sa.Column('mobile_number', sa.String(15), nullable=True),
        sa.Column('location', sa.String(200), nullable=True),
        sa.Column('specialization', sa.String(100), nullable=True),
        sa.Column('photo_id', sa.Integer(), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.ForeignKeyConstraint(['photo_id'], ['documents.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('idx_consulting_workshop_finance', 'consulting_workshops', ['finance_id'], unique=False)

    # Create consulting_brokers table
    op.create_table(
        'consulting_brokers',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('finance_id', sa.Integer(), nullable=False),
        sa.Column('broker_name', sa.String(120), nullable=False),
        sa.Column('mobile_number', sa.String(15), nullable=True),
        sa.Column('commission_type', sa.String(20), nullable=False, server_default='fixed'),
        sa.Column('default_commission', sa.Integer(), nullable=True),
        sa.Column('photo_id', sa.Integer(), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.ForeignKeyConstraint(['photo_id'], ['documents.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('idx_consulting_broker_finance', 'consulting_brokers', ['finance_id'], unique=False)

    # Create consulting_broker_commissions table
    op.create_table(
        'consulting_broker_commissions',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('finance_id', sa.Integer(), nullable=False),
        sa.Column('broker_id', sa.Integer(), nullable=False),
        sa.Column('vehicle_id', sa.BigInteger(), nullable=False),
        sa.Column('commission_amount', sa.Integer(), nullable=False),
        sa.Column('commission_type', sa.String(20), nullable=False, server_default='buy'),
        sa.Column('status', sa.Enum('pending', 'paid', name='commissionstatus'), nullable=False, server_default='pending'),
        sa.Column('paid_date', sa.DateTime(), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.ForeignKeyConstraint(['broker_id'], ['consulting_brokers.id'], ),
        sa.ForeignKeyConstraint(['vehicle_id'], ['auto_consulting.id'], ),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('idx_consulting_broker_commission_broker', 'consulting_broker_commissions', ['broker_id'], unique=False)
    op.create_index('idx_consulting_broker_commission_vehicle', 'consulting_broker_commissions', ['vehicle_id'], unique=False)
    op.create_index('idx_consulting_broker_commission_finance', 'consulting_broker_commissions', ['finance_id'], unique=False)
    op.create_index('idx_consulting_broker_commission_status', 'consulting_broker_commissions', ['status'], unique=False)

    # Add dealer_id column to auto_consulting table
    op.add_column('auto_consulting', sa.Column('dealer_id', sa.Integer(), nullable=True))
    op.create_index('ix_auto_consulting_dealer_id', 'auto_consulting', ['dealer_id'], unique=False)
    op.create_foreign_key('fk_auto_consulting_dealer', 'auto_consulting', 'consulting_dealers', ['dealer_id'], ['id'])

    # Add workshop_id column to vehicle_expenses table
    op.add_column('vehicle_expenses', sa.Column('workshop_id', sa.Integer(), nullable=True))
    op.create_index('ix_vehicle_expenses_workshop_id', 'vehicle_expenses', ['workshop_id'], unique=False)
    op.create_foreign_key('fk_vehicle_expenses_workshop', 'vehicle_expenses', 'consulting_workshops', ['workshop_id'], ['id'])


def downgrade() -> None:
    """Downgrade schema."""
    # Remove foreign keys and columns from existing tables
    op.drop_constraint('fk_vehicle_expenses_workshop', 'vehicle_expenses', type_='foreignkey')
    op.drop_index('ix_vehicle_expenses_workshop_id', table_name='vehicle_expenses')
    op.drop_column('vehicle_expenses', 'workshop_id')

    op.drop_constraint('fk_auto_consulting_dealer', 'auto_consulting', type_='foreignkey')
    op.drop_index('ix_auto_consulting_dealer_id', table_name='auto_consulting')
    op.drop_column('auto_consulting', 'dealer_id')

    # Drop new tables
    op.drop_index('idx_consulting_broker_commission_status', table_name='consulting_broker_commissions')
    op.drop_index('idx_consulting_broker_commission_finance', table_name='consulting_broker_commissions')
    op.drop_index('idx_consulting_broker_commission_vehicle', table_name='consulting_broker_commissions')
    op.drop_index('idx_consulting_broker_commission_broker', table_name='consulting_broker_commissions')
    op.drop_table('consulting_broker_commissions')

    op.drop_index('idx_consulting_broker_finance', table_name='consulting_brokers')
    op.drop_table('consulting_brokers')

    op.drop_index('idx_consulting_workshop_finance', table_name='consulting_workshops')
    op.drop_table('consulting_workshops')

    op.drop_index('idx_consulting_dealer_finance', table_name='consulting_dealers')
    op.drop_table('consulting_dealers')
