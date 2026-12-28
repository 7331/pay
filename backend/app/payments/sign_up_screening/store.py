"""ip-api answers cached for an hour, keyed by the salted IP hash, and the marker that ip-api rejected the key (PLAN.md
section 9)."""

from redis.asyncio import Redis

from app.infrastructure.ip_api.models import IPAddressReputation
from app.infrastructure.redis.keys import RedisKeyBuilder

VERDICT_CACHE_SECONDS = 60 * 60
# Every lookup while the key is rejected writes it again; the API's check reads it once a minute.
IP_API_KEY_REJECTION_MARKER_SECONDS = 10 * 60


class ScreeningStore:
    def __init__(self, *, client: Redis) -> None:
        self.client = client
        self.ip_api_key_rejection_key = RedisKeyBuilder().build("screening", "v1", "ip_api_key_rejected")

    def build_reputation_key(self, client_ip_hash: str) -> str:
        return RedisKeyBuilder().build("screening", "v1", "reputation", client_ip_hash)

    async def find_reputation(self, client_ip_hash: str) -> IPAddressReputation | None:
        cached = await self.client.get(self.build_reputation_key(client_ip_hash))
        return IPAddressReputation.model_validate_json(cached) if cached is not None else None

    async def write_reputation(self, client_ip_hash: str, *, reputation: IPAddressReputation) -> None:
        await self.client.set(
            self.build_reputation_key(client_ip_hash),
            reputation.model_dump_json(by_alias=True),
            ex=VERDICT_CACHE_SECONDS,
        )

    async def write_ip_api_key_rejection(self, ip_api_message: str) -> None:
        await self.client.set(self.ip_api_key_rejection_key, ip_api_message, ex=IP_API_KEY_REJECTION_MARKER_SECONDS)

    async def find_ip_api_key_rejection(self) -> str | None:
        """ip-api's message of the latest rejection within the marker's TTL ("" when it gave none), else None."""
        match await self.client.get(self.ip_api_key_rejection_key):
            case bytes() as marker:
                return marker.decode()
            case marker:
                return marker
