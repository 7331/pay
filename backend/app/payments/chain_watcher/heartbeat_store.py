from redis.asyncio import Redis

from app.infrastructure.redis.keys import RedisKeyBuilder
from app.payments.chain_watcher.models import WatcherHeartbeat

# Long past the healthcheck's limit, so `reconcile` can still say how long ago the last tick was.
WATCHER_HEARTBEAT_TTL_SECONDS = 900


class WatcherHeartbeatStore:
    """The watcher's heartbeat in Redis, one key per chain written after every completed tick (2026-10-12).

    A copy with a TTL, as everything in Redis here: ``SET`` with ``EX`` replaces the value and
    its time to live on every write (https://redis.io/docs/latest/commands/set/), so a watcher that stops ticking leaves
    a key that ages and then disappears. Redis rather than a file in the container: ``reconcile`` (run in another
    container) reads it too, and the watcher container already reaches Redis on the stack's internal network."""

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
