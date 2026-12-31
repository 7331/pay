"""Opens Postgres and Redis for one process on its exit stack; a schema behind Alembic head stops the start."""

from contextlib import AsyncExitStack

from app.infrastructure.postgres.client import Database
from app.infrastructure.redis.client import RedisClient
from app.shared.configuration import ApplicationSettings


async def open_stores(
    exit_stack: AsyncExitStack,
    *,
    application_settings: ApplicationSettings,
    application_name: str,
    pool_size: int,
    side_transaction_pool_size: int | None = None,
) -> tuple[Database, RedisClient]:
    database = Database(
        application_settings.database_url,
        application_name=application_name,
        pool_size=pool_size,
        side_transaction_pool_size=side_transaction_pool_size,
    )
    exit_stack.push_async_callback(database.close)
    await database.assert_at_head()
    redis_client = RedisClient(application_settings.redis_url, client_name=application_name)
    exit_stack.push_async_callback(redis_client.close)
    await redis_client.initialize()
    return database, redis_client
