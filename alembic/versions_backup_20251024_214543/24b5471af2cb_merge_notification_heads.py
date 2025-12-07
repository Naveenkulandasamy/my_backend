"""merge_notification_heads

Revision ID: 24b5471af2cb
Revises: 1723e8d9c77e, add_notification_tables
Create Date: 2025-09-26 09:31:54.404387

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '24b5471af2cb'
down_revision: Union[str, Sequence[str], None] = ('1723e8d9c77e', 'add_notification_tables')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
