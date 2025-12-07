"""add_device_id_to_expo_tokens

Revision ID: b3cbc0f3bf0d
Revises: 1d82a3d8249d
Create Date: 2025-09-28 13:48:01.238613

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b3cbc0f3bf0d'
down_revision: Union[str, Sequence[str], None] = '1d82a3d8249d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
