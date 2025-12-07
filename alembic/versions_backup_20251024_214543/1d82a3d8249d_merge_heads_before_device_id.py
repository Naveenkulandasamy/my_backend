"""merge_heads_before_device_id

Revision ID: 1d82a3d8249d
Revises: create_expo_tokens, create_notification_system
Create Date: 2025-09-28 13:47:35.407802

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '1d82a3d8249d'
down_revision: Union[str, Sequence[str], None] = ('create_expo_tokens', 'create_notification_system')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
