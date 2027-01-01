"""Pauses every account's Discord sends, for all API processes, in Redis. Discord blocks an IP
after 10,000 invalid requests in 10 minutes, so we stop at a fifth of that
(https://github.com/discord/discord-api-docs/blob/main/developers/topics/rate-limits.mdx). When Redis is down the sends
go on, since Discord's own answers still pause each account."""

import asyncio
from datetime import UTC, datetime

from redis.asyncio import Redis
from redis.exceptions import RedisError
import structlog

from app.infrastructure.redis.client import build_redis_key

logger = structlog.get_logger(__name__)


class DiscordSendPauseStore:
    def __init__(self, *, client: Redis) -> None:
        self.client = client
        self.discord_sends_paused_key = build_redis_key("account_webhooks", "v1", "discord_sends_paused")

    def build_invalid_discord_requests_key(self, window_index: int) -> str:
        return build_redis_key("account_webhooks", "v1", "invalid_discord_requests", window_index)

    async def is_discord_sending_paused(self) -> bool:
        try:
            async with asyncio.timeout(0.5):
                return bool(await self.client.exists(self.discord_sends_paused_key))
        except RedisError, TimeoutError:
            logger.warning("Discord send pauses could not reach Redis; sends go on unpaused", step="read")
            return False

    async def pause_discord_sending(self, *, pause_seconds: float, reason: str) -> None:
        """Pauses every Discord send for ``pause_seconds``; a longer pause already set stays."""
        pause_milliseconds = max(1, round(pause_seconds * 1000))
        try:
            if not await self.client.set(self.discord_sends_paused_key, reason, nx=True, px=pause_milliseconds):
                await self.client.pexpire(self.discord_sends_paused_key, pause_milliseconds, gt=True)
        except RedisError, TimeoutError:
            logger.warning("Discord send pauses could not reach Redis; sends go on unpaused", step="pause")
            return
        logger.warning("Every account's Discord sends paused", reason=reason, pause_seconds=round(pause_seconds))

    async def count_invalid_discord_request(self, *, invalid_discord_request_window_seconds: int = 600) -> None:
        """Counts one 401, 403 or unshared 429; the count reaching the budget pauses sends until the window ends."""
        now = datetime.now(UTC).timestamp()
        window_index = int(now // invalid_discord_request_window_seconds)
        key = self.build_invalid_discord_requests_key(window_index)
        try:
            async with self.client.pipeline(transaction=True) as pipeline:
                pipeline.incr(key)
                pipeline.expire(key, invalid_discord_request_window_seconds)
                invalid_request_count, _expire_set = await pipeline.execute()
        except RedisError, TimeoutError:
            logger.warning("Discord send pauses could not reach Redis; sends go on unpaused", step="count")
            return
        if int(invalid_request_count) >= 2000:
            window_end = (window_index + 1) * invalid_discord_request_window_seconds
            await self.pause_discord_sending(pause_seconds=window_end - now, reason="invalid_request_budget")
