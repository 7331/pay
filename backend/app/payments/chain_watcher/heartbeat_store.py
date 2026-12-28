from redis.asyncio import Redis

from app.infrastructure.redis.keys import RedisKeyBuilder
from app.payments.chain_watcher.models import WatcherHeartbeat

# Long past the healthcheck's limit, so `reconcile` can still say how long ago the last tick was.
WATCHER_HEARTBEAT_TTL_SECONDS = 900


class WatcherHeartbeatStore:
    """The watcher's sign of life in Redis, written after every completed tick. It expires, so a watcher that stops
    leaves a key that ages and then disappears. It is in Redis and not in a file because ``reconcile`` reads it from
    another container."""

    def __init__(self, *, client: Redis) -> None:
        self.client = client

    def watcher_heartbeat_key(self, chain_key: str) -> str:
        return RedisKeyBuilder().build("watcher", "v1", "heartbeat", chain_key)

    async def write_heartbeat(self, heartbeat: WatcherHeartbeat) -> None:
        await self.client.set(
            self.watcher_heartbeat_key(heartbeat.chain_key),
            heartbeat.model_dump_json(),
            ex=WATCHER_HEARTBEAT_TTL_SECONDS,
        )

    async def find_heartbeat(self, chain_key: str) -> WatcherHeartbeat | None:
        stored = await self.client.get(self.watcher_heartbeat_key(chain_key))
        return WatcherHeartbeat.model_validate_json(stored) if stored is not None else None
