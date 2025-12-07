"""merge_heads

Revision ID: 9f67b4b4cf98
Revises: d9c072d97992, rename_rehp_005
Create Date: 2025-09-15 02:11:44.212124

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9f67b4b4cf98'
down_revision: Union[str, Sequence[str], None] = ('d9c072d97992', 'rename_rehp_005')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
