"""The watcher container's health check, ``python -m app.watcher_healthcheck``. It exits 0 while every watched chain
completed a tick recently, which it reads from the heartbeat in Redis. Monero chains are skipped while
``PAY_MONERO_SIDECAR_URL`` is empty, since the watcher does not watch them then."""

import sys

from redis.exceptions import RedisError
import uvloop

from app.config import ApplicationSettings
from app.infrastructure.monero_sidecar_api.configuration import MoneroSidecarSettings
from app.infrastructure.redis.client import RedisClient
from app.payments.chain_watcher.heartbeat_service import (
    WATCHER_HEARTBEAT_MAXIMUM_AGE_SECONDS,
    WatcherHeartbeatService,
)
from app.payments.chain_watcher.monero_service import MONERO_HEARTBEAT_MAXIMUM_POLL_INTERVALS
from app.payments.chains.configuration import EnabledChainsReader
from app.payments.chains.models import EVMChainConfiguration, MoneroChainConfiguration
from app.shared.logging_configurator import LoggingConfigurator


class WatcherHealthCheck:
    """Compares the age of each watched chain's heartbeat with the oldest it may be, and prints what it found."""

    def list_maximum_heartbeat_age_seconds_by_chain_key(self) -> dict[str, float]:
        """Per chain the watcher runs a loop for, the oldest its last completed tick may be; a Monero chain with no
        sidecar configured is reported idle and left out."""
        maximum_age_seconds_by_chain_key: dict[str, float] = {}
        for chain in EnabledChainsReader().read_enabled_chains():
            match chain:
                case EVMChainConfiguration() if chain.factory_address is not None:
                    maximum_age_seconds_by_chain_key[chain.key] = WATCHER_HEARTBEAT_MAXIMUM_AGE_SECONDS
                case MoneroChainConfiguration():
                    if not MoneroSidecarSettings().monero_sidecar_url:
                        sys.stdout.write(f"{chain.key}: idle, no sidecar configured (PAY_MONERO_SIDECAR_URL empty)\n")
                        continue
                    maximum_age_seconds_by_chain_key[chain.key] = (
                        MONERO_HEARTBEAT_MAXIMUM_POLL_INTERVALS * chain.poll_interval_seconds
                    )
        return maximum_age_seconds_by_chain_key

    async def check_heartbeats(self) -> bool:
        """False when a watched chain's last completed tick is too old or missing, or Redis did not answer."""
        maximum_age_seconds_by_chain_key = self.list_maximum_heartbeat_age_seconds_by_chain_key()
        redis_client = RedisClient(ApplicationSettings().redis_url, client_name="pay-watcher-healthcheck")
        try:
            heartbeat_service = WatcherHeartbeatService(redis_client.client)
            every_chain_ticking = True
            for chain_key, maximum_age_seconds in maximum_age_seconds_by_chain_key.items():
                seconds_since_tick = await heartbeat_service.find_seconds_since_last_tick(chain_key)
                ticking = seconds_since_tick is not None and seconds_since_tick <= maximum_age_seconds
                last_tick_text = "no tick recorded" if seconds_since_tick is None else f"{seconds_since_tick:.0f} s ago"
                sys.stdout.write(f"{chain_key}: last completed tick {last_tick_text}\n")
                every_chain_ticking = every_chain_ticking and ticking
        except RedisError as error:
            sys.stdout.write(f"redis did not answer: {type(error).__name__}\n")
            return False
        finally:
            await redis_client.close()
        return every_chain_ticking


if __name__ == "__main__":
    # Its own log lines (the Redis client's) are not health output.
    LoggingConfigurator().configure_logging("WARNING")
    sys.exit(0 if uvloop.run(WatcherHealthCheck().check_heartbeats()) else 1)
