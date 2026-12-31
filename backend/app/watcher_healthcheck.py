"""The watcher container's health check, ``python -m app.watcher_healthcheck``. It exits 0 while any watched chain
completed a tick recently (the heartbeat in Redis), or while there is none to watch: Monero without a sidecar is not
watched. One silent chain is its nodes' outage, not a broken watcher, and ``APIAlertChecks`` alerts about it."""

import sys

from redis.exceptions import RedisError
import uvloop

from app.config import read_application_settings
from app.infrastructure.monero_sidecar_api.configuration import MoneroSidecarSettings
from app.infrastructure.redis.client import RedisClient
from app.payments.chain_watcher.heartbeat_service import (
    MONERO_HEARTBEAT_MAXIMUM_POLL_INTERVALS,
    WATCHER_HEARTBEAT_MAXIMUM_AGE_SECONDS,
    WatcherHeartbeatService,
)
from app.payments.chains.configuration import EnabledChainsReader
from app.payments.chains.models import ChainConfiguration, EVMChainConfiguration, MoneroChainConfiguration
from app.shared.logging_configurator import configure_logging


class WatcherHealthCheck:
    """Compares the age of each watched chain's heartbeat with the oldest it may be, and prints what it found."""

    def list_maximum_heartbeat_age_seconds_by_chain_key(
        self, enabled_chains: list[ChainConfiguration], *, heartbeat_service: WatcherHeartbeatService
    ) -> dict[str, float]:
        """Per chain the watcher runs a loop for, the oldest its last completed tick may be; a Monero chain with no
        sidecar configured is reported idle and left out."""
        monero_sidecar_is_configured = bool(MoneroSidecarSettings().monero_sidecar_url)
        maximum_age_seconds_by_chain_key: dict[str, float] = {}
        for chain in enabled_chains:
            is_watched = heartbeat_service.is_watched(chain, monero_sidecar_is_configured=monero_sidecar_is_configured)
            match chain:
                case EVMChainConfiguration() if is_watched:
                    maximum_age_seconds_by_chain_key[chain.key] = WATCHER_HEARTBEAT_MAXIMUM_AGE_SECONDS
                case MoneroChainConfiguration() if is_watched:
                    maximum_age_seconds_by_chain_key[chain.key] = (
                        MONERO_HEARTBEAT_MAXIMUM_POLL_INTERVALS * chain.poll_interval_seconds
                    )
                case MoneroChainConfiguration():
                    sys.stdout.write(f"{chain.key}: idle, no sidecar configured (PAY_MONERO_SIDECAR_URL empty)\n")
        return maximum_age_seconds_by_chain_key

    async def check_heartbeats(self) -> bool:
        """False when every watched chain's last completed tick is too old or missing, or Redis did not answer."""
        enabled_chains = EnabledChainsReader().read_enabled_chains()
        settings = read_application_settings()
        redis_client = RedisClient(settings.redis_url, client_name="pay-watcher-healthcheck")
        try:
            heartbeat_service = WatcherHeartbeatService(redis_client.client)
            maximum_age_seconds_by_chain_key = self.list_maximum_heartbeat_age_seconds_by_chain_key(
                enabled_chains, heartbeat_service=heartbeat_service
            )
            any_chain_ticking = not maximum_age_seconds_by_chain_key
            for chain_key, maximum_age_seconds in maximum_age_seconds_by_chain_key.items():
                seconds_since_tick = await heartbeat_service.find_seconds_since_last_tick(chain_key)
                ticking = seconds_since_tick is not None and seconds_since_tick <= maximum_age_seconds
                last_tick_text = "no tick recorded" if seconds_since_tick is None else f"{seconds_since_tick:.0f} s ago"
                sys.stdout.write(f"{chain_key}: last completed tick {last_tick_text}\n")
                any_chain_ticking = any_chain_ticking or ticking
        except RedisError as error:
            sys.stdout.write(f"redis did not answer: {type(error).__name__}\n")
            return False
        finally:
            await redis_client.close()
        return any_chain_ticking


if __name__ == "__main__":
    # Its own log lines (the Redis client's) are not health output.
    configure_logging("WARNING")
    sys.exit(0 if uvloop.run(WatcherHealthCheck().check_heartbeats()) else 1)
