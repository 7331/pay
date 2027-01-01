"""Alembic environment: a throwaway async engine from DATABASE_URL."""

from alembic import context
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import create_async_engine
import uvloop

from app.infrastructure.postgres.base import Base
import app.payments.account_events.tables
import app.payments.account_webhooks.tables
import app.payments.accounts.tables
import app.payments.chain_watcher.tables
import app.payments.invoice_schedules.tables
import app.payments.invoices.tables
import app.payments.monero_wallets.tables
import app.payments.payment_links.tables
import app.payments.price_quotes.tables
import app.payments.settlements.tables
import app.payments.static_deposit_addresses.tables  # noqa: F401  # registers every table on Base.metadata
from app.shared.configuration import DatabaseSettings

target_metadata = Base.metadata


def run_migrations_on_connection(connection: Connection) -> None:
    # One transaction per migration: a migration's ``autocommit_block()`` (0016's ALTER TYPE ... ADD VALUE)
    # "unconditionally" commits the transaction before it, which with one transaction for the whole run would commit
    # every earlier migration of the run halfway; Alembic recommends this setting for that block
    # (https://alembic.sqlalchemy.org/en/latest/api/runtime.html#alembic.runtime.migration.MigrationContext.autocommit_block,
    # 2026-10-13).
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        transaction_per_migration=True,
        # Some foreign keys exist only in the database, because the table's domain may not import the one it points to:
        # autogenerate leaves them alone.
        include_object=lambda _schema_item, _name, type_, reflected, compare_to: (
            not (type_ == "foreign_key_constraint" and reflected and compare_to is None)
        ),
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    engine = create_async_engine(DatabaseSettings().database_url)
    async with engine.connect() as connection:
        await connection.run_sync(run_migrations_on_connection)
    await engine.dispose()


uvloop.run(run_async_migrations())
