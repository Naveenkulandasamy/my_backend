# alembic/env.py

from logging.config import fileConfig
from sqlalchemy import engine_from_config, pool
from alembic import context
import os, sys

# ────────────────── Config & Logging ──────────────────

# this is the Alembic Config object, which provides
# access to the values within the .ini file.
config = context.config

# override the URL in alembic.ini (optional—you can also set this in alembic.ini)


# Interpret the config file for Python logging.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# ──────────── Make your app importable ────────────

# adjust the path so that "from models import Base" works:
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

# ──────────── Import your metadata ────────────

# Change this to wherever your Base() lives:
from models import Base  
target_metadata = Base.metadata

# ──────────── Offline Migrations ────────────

def run_migrations_offline() -> None:
    """Run migrations without a live DB connection."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()

# ──────────── Online Migrations ────────────

def run_migrations_online() -> None:
    """Run migrations against a live DB."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()

# ──────────── Entry Point ────────────

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
