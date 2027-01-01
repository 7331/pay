"""Rate limits in Redis with GCRA: each scope keeps one timestamp, and a burst can spend the whole window at once. One
Lua call reads and writes it, so two requests cannot both take the last slot."""

import math

from redis.asyncio import Redis
from redis.exceptions import RedisError
import structlog

from app.infrastructure.redis.client import build_redis_key

logger = structlog.get_logger(__name__)


class RateLimiter:
    def __init__(self, client: Redis) -> None:
        self.client = client
        # KEYS[1] = the scope's TAT key. ARGV: [1] window (ms), [2] limit. Returns 0 on admit, else the milliseconds
        # until the next slot (at least 1).
        # library: `increx` counts per fixed window and tells no wait, and Redis 8.8 dropped its GCRA command again
        self.script = client.register_script("""
local server_time = redis.call('TIME')
local now = tonumber(server_time[1]) * 1000 + math.floor(tonumber(server_time[2]) / 1000)
local window = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
local interval = window / limit
local tat = tonumber(redis.call('GET', KEYS[1]) or now)
if tat < now then tat = now end
local new_tat = tat + interval
local allow_at = new_tat - window
if now < allow_at then
  return math.ceil(allow_at - now)
end
redis.call('SET', KEYS[1], new_tat, 'PX', math.ceil(new_tat - now))
return 0
""")

    async def seconds_until_admitted(self, scope: str, *, limit: int, window_seconds: int) -> int:
        """Spend one slot of ``scope``'s budget: 0 when admitted, else the whole seconds until its next slot.
        Fails open: a Redis error logs and admits, so a Redis outage never takes the read API down."""
        try:
            wait_milliseconds = int(
                await self.script(keys=[build_redis_key("rate", scope)], args=[window_seconds * 1000, limit])
            )
        except RedisError, TimeoutError:
            logger.warning("Rate limiter could not reach Redis; the budget degraded", scope_kind=scope.split(":", 1)[0])
            return 0
        return math.ceil(wait_milliseconds / 1000)
