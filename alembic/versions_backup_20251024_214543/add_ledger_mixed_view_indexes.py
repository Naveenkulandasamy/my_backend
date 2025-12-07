"""Add optimized indexes for ledger mixed view performance

Revision ID: add_ledger_mixed_view_indexes
Revises: 
Create Date: 2025-08-31 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = 'add_ledger_mixed_view_indexes'
down_revision = None  # Set this to the latest revision ID
branch_labels = None
depends_on = None


def upgrade():
    # Create optimized indexes for mixed view performance with millions of rows
    # Use IF NOT EXISTS logic to handle cases where indexes already exist
    
    from sqlalchemy import text
    connection = op.get_bind()
    
    # Check and create indexes only if they don't exist
    indexes = [
        ('idx_fin_date_id', ['finance_id', 'txn_date', 'txn_id']),
        ('idx_fin_group_customer', ['finance_id', 'txn_group', 'customer_id']),
        ('idx_fin_source', ['finance_id', 'source']),
        ('idx_fin_date_source', ['finance_id', 'txn_date', 'source'])
    ]
    
    for index_name, columns in indexes:
        try:
            # Check if index exists
            result = connection.execute(text("""
                SELECT COUNT(*) 
                FROM information_schema.statistics 
                WHERE table_schema = DATABASE() 
                AND table_name = 'ledger_txn' 
                AND index_name = :index_name
            """), {"index_name": index_name})
            
            if result.scalar() == 0:
                op.create_index(index_name, 'ledger_txn', columns, unique=False)
        except Exception as e:
            print(f"Skipping index {index_name}: {str(e)}")


def downgrade():
    # Drop the indexes
    op.drop_index('idx_fin_date_source', table_name='ledger_txn')
    op.drop_index('idx_fin_source', table_name='ledger_txn')
    op.drop_index('idx_fin_group_customer', table_name='ledger_txn')
    op.drop_index('idx_fin_date_id', table_name='ledger_txn')