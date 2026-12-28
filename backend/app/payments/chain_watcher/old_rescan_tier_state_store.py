from pydantic import ValidationError
from redis.asyncio import Redis

from app.infrastructure.redis.keys import RedisKeyBuilder
from app.payments.chain_watcher.models import OldRescanTierState


class OldRescanTierStateStore:
    """The old rescan tier's running pass in Redis, one key per chain written after every applied slice (2026-10-13):
    a copy with a TTL, as the heartbeat is (``heartbeat_store.py``)."""

    def __init__(self, *, client: Redis) -> None:
        self.client = client

    def old_rescan_tier_state_key(self, chain_key: str) -> str:
        return RedisKeyBuilder().build("watcher", "v1", "old_rescan_tier_state", chain_key)

    async def write_old_rescan_tier_state(self, state: OldRescanTierState, *, ttl_seconds: int) -> None:
        await self.client.set(self.old_rescan_tier_state_key(state.chain_key), state.model_dump_json(), ex=ttl_seconds)

    async def find_old_rescan_tier_state(self, chain_key: str) -> OldRescanTierState | None:
        """None when no state is kept, or one this code no longer reads (the next pass then starts afresh)."""
        stored = await self.client.get(self.old_rescan_tier_state_key(chain_key))
        if stored is None:
            return None
        try:
            return OldRescanTierState.model_validate_json(stored)
        except ValidationError:
            return None
