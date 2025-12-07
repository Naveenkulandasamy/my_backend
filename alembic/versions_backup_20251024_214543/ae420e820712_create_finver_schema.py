"""create_finver_schema

Revision ID: ae420e820712
Revises: 35d21324a239
Create Date: 2025-08-29 23:37:59.126293

"""
from typing import Sequence, Union
import sys
import os

from alembic import op
import sqlalchemy as sa

# Add parent directory to path to import models
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from models import Base

# revision identifiers, used by Alembic.
revision: str = 'ae420e820712'
down_revision: Union[str, Sequence[str], None] = '35d21324a239'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create finver database and all tables."""
    # Create the finver database
    op.execute("CREATE DATABASE IF NOT EXISTS finver")
    
    # Get the current database name to use as reference
    current_db = "fver"  # Your current database name
    
    # Create all tables in the finver database by copying structure
    tables_to_create = [
        "addresses", "finances", "attachments", "guarantors", "customers", 
        "customer_phones", "vehicles", "loans", "loan_schedules", "payments",
        "ledger_txn", "rollup_daily", "rollup_monthly", "amount_in_hand",
        "due_reminders", "auth_users", "otp_codes", "expenses", "refresh_sessions",
        "vehicle_expenses", "vehicle_documents", "vehicle_photos", "auto_consulting",
        "documents"
    ]
    
    for table_name in tables_to_create:
        op.execute(f"CREATE TABLE finver.{table_name} LIKE {current_db}.{table_name}")


def downgrade() -> None:
    """Drop finver database and all its tables."""
    op.execute("DROP DATABASE IF EXISTS finver")
