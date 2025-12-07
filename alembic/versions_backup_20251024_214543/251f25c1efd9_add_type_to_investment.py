"""add_type_to_investment

Revision ID: 251f25c1efd9
Revises: b3cbc0f3bf0d
Create Date: 2025-10-07 09:09:26.299013

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '251f25c1efd9'
down_revision: Union[str, Sequence[str], None] = 'b3cbc0f3bf0d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Add type column to investment table with default value 'invest'
    op.add_column('investment', sa.Column('type', sa.String(length=20), nullable=False, server_default='invest'))


def downgrade() -> None:
    """Downgrade schema."""
    # Remove type column from investment table
    op.drop_column('investment', 'type')
