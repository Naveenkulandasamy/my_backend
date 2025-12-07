"""Add owner_business_mode table

Revision ID: abb7198157d5
Revises: d6cfdcb9bef1
Create Date: 2025-11-24 22:44:19.208752

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'abb7198157d5'
down_revision: Union[str, Sequence[str], None] = 'd6cfdcb9bef1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
