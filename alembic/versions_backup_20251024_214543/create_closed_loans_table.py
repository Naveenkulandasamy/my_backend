"""create closed_loans table

Revision ID: create_closed_loans_001
Revises:
Create Date: 2025-10-10

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import Index


# revision identifiers, used by Alembic.
revision = 'create_closed_loans_001'
down_revision = None  # Update this with the latest revision
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'closed_loans',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('loan_id', sa.BigInteger(), nullable=False),
        sa.Column('finance_id', sa.BigInteger(), nullable=False),
        sa.Column('customer_id', sa.BigInteger(), nullable=False),
        sa.Column('closed_date', sa.Date(), nullable=False),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=True),
        sa.ForeignKeyConstraint(['customer_id'], ['customers.customer_id'], ),
        sa.ForeignKeyConstraint(['finance_id'], ['finances.finance_id'], ),
        sa.ForeignKeyConstraint(['loan_id'], ['loans.loan_id'], ),
        sa.PrimaryKeyConstraint('id')
    )

    op.create_index('idx_closed_loan_finance', 'closed_loans', ['finance_id'], unique=False)
    op.create_index('idx_closed_loan_date', 'closed_loans', ['closed_date'], unique=False)
    op.create_index('idx_closed_loan_unique', 'closed_loans', ['loan_id'], unique=True)


def downgrade():
    op.drop_index('idx_closed_loan_unique', table_name='closed_loans')
    op.drop_index('idx_closed_loan_date', table_name='closed_loans')
    op.drop_index('idx_closed_loan_finance', table_name='closed_loans')
    op.drop_table('closed_loans')
