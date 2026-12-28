"""The watcher's sign of life in Redis, "a tick of this chain just completed", written after every completed tick.
``python -m app.watcher_healthcheck`` (the watcher container's compose healthcheck), the API and ``reconcile`` read
its age."""

from datetime import UTC, datetime

from redis.asyncio import Redis
from redis.exceptions import RedisError
import structlog

from app.infrastructure.redis.keys import RedisKeyBuilder
from app.payments.chain_watcher.models import WatcherHeartbeat
from app.payments.chains.models import ChainConfiguration, EVMChainConfiguration, MoneroChainConfiguration

logger = structlog.get_logger(__name__)

# A tick runs every poll interval (1-2 s) and gives up after TICK_TIMEOUT_SECONDS (90 s); a minute with no completed
# tick means every endpoint is failing or the loop is stuck.
WATCHER_HEARTBEAT_MAXIMUM_AGE_SECONDS = 60
# The watcher counts as healthy on a Monero chain while the sidecar answered within this many poll intervals.
MONERO_HEARTBEAT_MAXIMUM_POLL_INTERVALS = 3
# Long past the healthcheck's limit, so `reconcile` can still say how long ago the last tick was. Then the key expires,
# so a watcher that stops leaves nothing behind.
WATCHER_HEARTBEAT_TTL_SECONDS = 900


class WatcherHeartbeatService:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    def build_heartbeat_key(self, chain_key: str) -> str:
        return RedisKeyBuilder().build("watcher", "v1", "heartbeat", chain_key)

    def is_watched(self, chain: ChainConfiguration, *, monero_sidecar_is_configured: bool) -> bool:
        """Whether the watcher runs a loop for this chain: an EVM chain once its factory is deployed, a Monero chain
        while a sidecar is configured."""
        match chain:
            case EVMChainConfiguration():
                return chain.factory_address is not None
            case MoneroChainConfiguration():
                return monero_sidecar_is_configured
            case _:
                raise NotImplementedError

    async def record_completed_tick(self, chain_key: str) -> None:
        heartbeat = WatcherHeartbeat(chain_key=chain_key, completed_at_timestamp=datetime.now(UTC).timestamp())
        try:
            await self.redis.set(
                self.build_heartbeat_key(chain_key), heartbeat.model_dump_json(), ex=WATCHER_HEARTBEAT_TTL_SECONDS
            )
        except RedisError:
            logger.warning(
                "The watcher's heartbeat could not be written to Redis; the container healthcheck will see it stale",
                chain_key=chain_key,
            )

    async def find_seconds_since_last_tick(self, chain_key: str) -> float | None:
        """None when no tick completed within the key's TTL (or ever)."""
        if (stored := await self.redis.get(self.build_heartbeat_key(chain_key))) is None:
            return None
        heartbeat = WatcherHeartbeat.model_validate_json(stored)
        return max(0.0, datetime.now(UTC).timestamp() - heartbeat.completed_at_timestamp)
