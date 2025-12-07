"""rename rehp columns for flexibility

Revision ID: rename_rehp_005
Revises: rehp_tracking_001
Create Date: 2025-09-14 13:30:00.000000

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = 'rename_rehp_005'
down_revision = 'rehp_tracking_001'
branch_labels = None
depends_on = None


def upgrade():
    # Step 1: Add new columns
    op.add_column('rehp_tracking', sa.Column('linked_from_hp_id', sa.String(50), nullable=True))
    op.add_column('rehp_tracking', sa.Column('root_hp_id', sa.String(50), nullable=True))
    op.add_column('rehp_tracking', sa.Column('chain_position', sa.Integer(), nullable=True))

    # Step 2: Migrate data from old columns to new columns
    op.execute("UPDATE rehp_tracking SET linked_from_hp_id = base_hp_id")
    op.execute("UPDATE rehp_tracking SET root_hp_id = base_hp_id")
    op.execute("UPDATE rehp_tracking SET chain_position = rehp_sequence")

    # Step 3: Make the new columns NOT NULL now that they have data
    op.alter_column('rehp_tracking', 'root_hp_id',
                   existing_type=sa.String(50),
                   nullable=False)
    op.alter_column('rehp_tracking', 'chain_position',
                   existing_type=sa.Integer(),
                   nullable=False)

    # Step 4: Drop the old columns
    op.drop_column('rehp_tracking', 'base_hp_id')
    op.drop_column('rehp_tracking', 'rehp_sequence')

    # Step 5: Add new indexes
    op.create_index('idx_rehp_finance_root', 'rehp_tracking', ['finance_id', 'root_hp_id'])
    op.create_index('idx_rehp_linked_from', 'rehp_tracking', ['finance_id', 'linked_from_hp_id'])


def downgrade():
    # Reverse all changes
    op.drop_index('idx_rehp_linked_from', table_name='rehp_tracking')
    op.drop_index('idx_rehp_finance_root', table_name='rehp_tracking')

    # Add back old columns
    op.add_column('rehp_tracking', sa.Column('base_hp_id', sa.String(50), nullable=True))
    op.add_column('rehp_tracking', sa.Column('rehp_sequence', sa.Integer(), nullable=True))

    # Migrate data back
    op.execute("UPDATE rehp_tracking SET base_hp_id = root_hp_id")
    op.execute("UPDATE rehp_tracking SET rehp_sequence = chain_position")

    # Make old columns NOT NULL
    op.alter_column('rehp_tracking', 'base_hp_id',
                   existing_type=sa.String(50),
                   nullable=False)
    op.alter_column('rehp_tracking', 'rehp_sequence',
                   existing_type=sa.Integer(),
                   nullable=False)

    # Drop new columns
    op.drop_column('rehp_tracking', 'chain_position')
    op.drop_column('rehp_tracking', 'root_hp_id')
    op.drop_column('rehp_tracking', 'linked_from_hp_id')