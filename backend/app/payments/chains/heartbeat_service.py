"""The watcher's sign of life in Redis, "a tick of this chain just completed", written after every completed tick.
``python -m app.watcher_healthcheck`` (the watcher container's compose healthcheck), the API and ``reconcile`` read
its age."""

from datetime import UTC, datetime

from redis.asyncio import Redis
from redis.exceptions import RedisError
import structlog

from app.infrastructure.redis.client import build_redis_key
from app.payments.chains.enums import ChainStatus
from app.payments.chains.models import ChainConfiguration, EVMChainConfiguration, MoneroChainConfiguration

logger = structlog.get_logger(__name__)


class WatcherHeartbeatService:
    def __init__(
        self,
        redis: Redis,
        *,
        # When the operator is alerted and payers are told: twice the container healthcheck's limit, so a deploy that
        # recreates the watcher (about a minute with its lock and RPC checks) does neither, and a watcher down for two
        # minutes does both.
        delayed_after_seconds: float = 120,
    ) -> None:
        self.redis = redis
        self.delayed_after_seconds = delayed_after_seconds

    def build_heartbeat_key(self, chain_key: str) -> str:
        return build_redis_key("watcher", "v2", "heartbeat", chain_key)

    def is_watched(self, chain: ChainConfiguration, *, monero_sidecar_is_configured: bool) -> bool:
        """Whether the watcher runs a loop for this chain: an EVM chain once its factory is deployed, a Monero chain
        while a sidecar is configured."""
        match chain:
            case EVMChainConfiguration():
                return chain.factory_address is not None
            case MoneroChainConfiguration():
                return monero_sidecar_is_configured
            case _:
                raise ValueError(f"unsupported chain configuration: {chain.key}")

    def get_maximum_heartbeat_age_seconds(self, chain: ChainConfiguration) -> float:
        """The oldest the last completed tick of a healthy watcher may be."""
        match chain:
            case EVMChainConfiguration():
                # A tick runs every poll interval (1-2 s) and gives up after 90 s; a minute with no completed tick means
                # every endpoint is failing or the loop is stuck.
                return 60
            case MoneroChainConfiguration():
                # Three poll intervals in which the sidecar did not answer.
                return 3 * chain.poll_interval_seconds
            case _:
                raise ValueError(f"unsupported chain configuration: {chain.key}")

    async def record_completed_tick(self, chain_key: str) -> None:
        try:
            await self.redis.set(
                self.build_heartbeat_key(chain_key),
                # Unix seconds, wall clock: other processes read it.
                str(datetime.now(UTC).timestamp()),
                # Long past the healthcheck's limit, so `reconcile` can still say how long ago the last tick was. Then
                # the key expires, so a watcher that stops leaves nothing behind.
                ex=900,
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
        return max(0.0, datetime.now(UTC).timestamp() - float(stored))

    async def find_chain_status(self, chain_key: str) -> ChainStatus | None:
        """None while Redis does not answer, which says nothing about the chain."""
        try:
            seconds_since_tick = await self.find_seconds_since_last_tick(chain_key)
        except RedisError:
            logger.warning("A chain's status could not be read from Redis", chain_key=chain_key)
            return None
        if seconds_since_tick is None or seconds_since_tick > self.delayed_after_seconds:
            return ChainStatus.DELAYED
        return ChainStatus.WORKING
