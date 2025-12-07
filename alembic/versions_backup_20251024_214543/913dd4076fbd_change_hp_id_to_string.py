"""change_hp_id_to_string

Revision ID: 913dd4076fbd
Revises: eee2303b7205
Create Date: 2025-09-11 00:00:09.932379

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '913dd4076fbd'
down_revision: Union[str, Sequence[str], None] = 'eee2303b7205'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Change hp_id from INTEGER to VARCHAR(50) in customers table
    op.alter_column('customers', 'hp_id',
                   existing_type=sa.INTEGER(),
                   type_=sa.String(50),
                   existing_nullable=False,
                   existing_server_default=None)
    
    # Change hp_id from INTEGER to VARCHAR(50) in due_reminders table
    op.alter_column('due_reminders', 'hp_id',
                   existing_type=sa.INTEGER(),
                   type_=sa.String(50),
                   existing_nullable=False,
                   existing_server_default=None)


def downgrade() -> None:
    """Downgrade schema."""
    # Change hp_id back from VARCHAR(50) to INTEGER in customers table
    op.alter_column('customers', 'hp_id',
                   existing_type=sa.String(50),
                   type_=sa.INTEGER(),
                   existing_nullable=False,
                   existing_server_default=None)
    
    # Change hp_id back from VARCHAR(50) to INTEGER in due_reminders table
    op.alter_column('due_reminders', 'hp_id',
                   existing_type=sa.String(50),
                   type_=sa.INTEGER(),
                   existing_nullable=False,
                   existing_server_default=None)
