# backend/migrations/env.py
import sys
from contextlib import nullcontext
from pathlib import Path
from logging.config import fileConfig
from alembic import context
from alembic.script import ScriptDirectory
from sqlalchemy import column, select, table

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from backend.app.db.database import async_engine, Base
from backend.app.db import models  # Ensure models are imported

# Load Alembic Config
config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Set target metadata
target_metadata = Base.metadata

async def run_migrations_online():
    """Run migrations asynchronously."""
    connectable = async_engine

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)


def postgres_version_schema(connection):
    schemas = connection.exec_driver_sql(
        """
        select n.nspname
        from pg_catalog.pg_class c
        join pg_catalog.pg_namespace n on n.oid = c.relnamespace
        where c.relname = 'alembic_version'
          and c.relkind in ('r', 'p')
          and c.relpersistence <> 't'
        order by n.nspname
        limit 2
        """
    ).scalars().all()
    if not schemas:
        return "public"
    if len(schemas) != 1:
        raise RuntimeError("Multiple PostgreSQL Alembic ledgers found")

    schema = schemas[0]
    ledger = table("alembic_version", column("version_num"), schema=schema)
    installed = set(connection.execute(select(ledger.c.version_num)).scalars())
    if installed:
        known = {revision.revision for revision in ScriptDirectory.from_config(config).walk_revisions()}
        if not installed <= known:
            raise RuntimeError("PostgreSQL Alembic ledger contains unknown QR Trust revisions")
    return schema


def do_run_migrations(connection):
    options = {}
    postgres = connection.dialect.name == "postgresql"
    # The catalog lookup starts a transaction. Own that transaction only
    # when the caller did not already open one.
    transaction = connection.begin() if postgres and not connection.in_transaction() else nullcontext()
    with transaction:
        if postgres:
            # QRTR / ALEM. All verifier replicas use the same lock in this
            # database, held through commit or rollback.
            connection.exec_driver_sql(
                "select pg_catalog.pg_advisory_xact_lock(1364350034, 1095517517)"
            )
            options["version_table_schema"] = postgres_version_schema(connection)
        context.configure(connection=connection, target_metadata=target_metadata, **options)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    context.configure(url=config.get_main_option("sqlalchemy.url"), target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()
else:
    # Programmatic callers may supply a sync SQLAlchemy connection (including
    # one received through AsyncConnection.run_sync) after checking its target.
    # Never fall back to the configured engine if that migration fails, and
    # leave the supplied connection's lifecycle to its caller.
    supplied_connection = config.attributes.get("connection")
    if supplied_connection is not None:
        do_run_migrations(supplied_connection)
    else:
        import asyncio
        asyncio.run(run_migrations_online())
