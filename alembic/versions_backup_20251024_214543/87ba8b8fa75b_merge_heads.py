"""merge heads

Revision ID: 87ba8b8fa75b
Revises: 56f42d77e0a4, add_ledger_mixed_view_indexes
Create Date: 2025-09-04 22:05:19.468540

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '87ba8b8fa75b'
down_revision: Union[str, Sequence[str], None] = ('56f42d77e0a4', 'add_ledger_mixed_view_indexes')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
