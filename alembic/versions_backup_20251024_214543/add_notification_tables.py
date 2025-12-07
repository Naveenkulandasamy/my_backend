"""Add notification tables

Revision ID: add_notification_tables
Revises:
Create Date: 2025-09-26 12:00:00.000000

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'add_notification_tables'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

def upgrade() -> None:
    # Add logged_in column to device_push table
    op.add_column('device_push', sa.Column('logged_in', sa.Boolean(), nullable=False, server_default='1'))

    # Extend expo_token column length in device_push
    op.alter_column('device_push', 'expo_token', type_=sa.String(500))

    # Add index for logged_in status
    op.create_index('idx_device_phone_logged_active', 'device_push', ['phone_no', 'logged_in', 'active'])

    # Create notification_settings table
    op.create_table('notification_settings',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('phone_no', sa.String(15), nullable=False),
        sa.Column('notifications_enabled', sa.Boolean(), nullable=False, server_default='1'),
        sa.Column('bill_notifications', sa.Boolean(), nullable=False, server_default='1'),
        sa.Column('payment_notifications', sa.Boolean(), nullable=False, server_default='1'),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('NOW()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.text('NOW()'), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('idx_notif_settings_phone', 'notification_settings', ['phone_no'], unique=True)

    # Create notification_templates table
    op.create_table('notification_templates',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('template_key', sa.String(100), nullable=False),
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('channel_id', sa.String(100), nullable=False),
        sa.Column('priority', sa.String(20), nullable=False, server_default='high'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default='1'),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('NOW()'), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('idx_template_key', 'notification_templates', ['template_key'], unique=True)

    # Create notification_logs table
    op.create_table('notification_logs',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('phone_no', sa.String(15), nullable=False),
        sa.Column('finance_id', sa.BigInteger(), nullable=False),
        sa.Column('expo_token', sa.String(500), nullable=False),
        sa.Column('template_key', sa.String(100), nullable=False),
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('status', sa.String(20), nullable=False, server_default='pending'),
        sa.Column('error_message', sa.Text(), nullable=True),
        sa.Column('sent_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('NOW()'), nullable=False),
        sa.ForeignKeyConstraint(['finance_id'], ['finances.finance_id']),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('idx_notif_log_phone_finance', 'notification_logs', ['phone_no', 'finance_id'])
    op.create_index('idx_notif_log_status', 'notification_logs', ['status'])

def downgrade() -> None:
    # Drop indexes and tables in reverse order
    op.drop_index('idx_notif_log_status')
    op.drop_index('idx_notif_log_phone_finance')
    op.drop_table('notification_logs')

    op.drop_index('idx_template_key')
    op.drop_table('notification_templates')

    op.drop_index('idx_notif_settings_phone')
    op.drop_table('notification_settings')

    op.drop_index('idx_device_phone_logged_active')
    op.drop_column('device_push', 'logged_in')

    # Note: Reverting expo_token column length might cause data loss
    # op.alter_column('device_push', 'expo_token', type_=sa.String(255))