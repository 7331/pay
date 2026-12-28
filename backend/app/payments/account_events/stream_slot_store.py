"""Counts how many event streams a session holds open, in Redis because the API runs several worker processes. Each
stream holds a lease it keeps renewing, so a killed process frees its slots within a minute. When Redis is down the
stream opens anyway, since the cap only stops abuse and ``/activity`` must keep working."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from http import HTTPStatus
import secrets

from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError
import structlog

from app.infrastructure.redis.keys import RedisKeyBuilder
from app.shared.enums import RequestErrorCode

logger = structlog.get_logger(__name__)

MAXIMUM_OPEN_STREAMS_PER_ACCOUNT_SESSION = 3
STREAM_SLOT_LEASE_SECONDS = 60
STREAM_SLOT_RENEW_INTERVAL_SECONDS = 20

# KEYS[1] = the session's sorted set. ARGV: [1] the stream's slot id, [2] lease (ms), [3] most open streams, [4] 1 to
# claim a slot (not past the cap), 0 to renew one (re-added if it lapsed). Returns 1 when the slot is held, else 0.
CLAIM_OR_RENEW_STREAM_SLOT_LUA = """
local server_time = redis.call('TIME')
local now = tonumber(server_time[1]) * 1000 + math.floor(tonumber(server_time[2]) / 1000)
local lease = tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
if ARGV[4] == '1' and redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[3]) then
  return 0
end
redis.call('ZADD', KEYS[1], now + lease, ARGV[1])
redis.call('PEXPIRE', KEYS[1], lease)
return 1
"""


class AccountEventStreamSlotStore:
    def __init__(self, *, client: Redis) -> None:
        self.client = client
        self.script = client.register_script(CLAIM_OR_RENEW_STREAM_SLOT_LUA)

    def build_stream_slots_key(self, account_session_id: int) -> str:
        return RedisKeyBuilder().build("account_events", "v1", "stream_slots", account_session_id)

    @asynccontextmanager
    async def hold_stream_slot(self, account_session_id: int) -> AsyncGenerator[None]:
        """One of the session's stream slots, renewed until the stream closes; 429 when all are held."""
        stream_slot_id = secrets.token_hex(16)
        if not await self.run_slot_script(account_session_id, stream_slot_id=stream_slot_id, step="claim"):
            raise HTTPException(
                status_code=HTTPStatus.TOO_MANY_REQUESTS, detail=RequestErrorCode.TOO_MANY_EVENT_STREAMS
            )
        renewal_task = asyncio.create_task(
            self.renew_stream_slot_until_cancelled(account_session_id, stream_slot_id=stream_slot_id)
        )
        try:
            yield
        finally:
            renewal_task.cancel()
            with suppress(asyncio.CancelledError):
                await renewal_task
            await self.release_stream_slot(account_session_id, stream_slot_id=stream_slot_id)

    async def renew_stream_slot_until_cancelled(self, account_session_id: int, *, stream_slot_id: str) -> None:
        while True:
            await asyncio.sleep(STREAM_SLOT_RENEW_INTERVAL_SECONDS)
            await self.run_slot_script(account_session_id, stream_slot_id=stream_slot_id, step="renew")

    async def release_stream_slot(self, account_session_id: int, *, stream_slot_id: str) -> None:
        try:
            await self.client.zrem(self.build_stream_slots_key(account_session_id), stream_slot_id)
        except (RedisError, TimeoutError):
            logger.warning(
                "Could not reach Redis to free an event stream slot; it frees itself when its lease ends",
                step="release",
            )

    async def run_slot_script(self, account_session_id: int, *, stream_slot_id: str, step: str) -> bool:
        try:
            slot_held = await self.script(
                keys=[self.build_stream_slots_key(account_session_id)],
                args=[
                    stream_slot_id,
                    STREAM_SLOT_LEASE_SECONDS * 1000,
                    MAXIMUM_OPEN_STREAMS_PER_ACCOUNT_SESSION,
                    1 if step == "claim" else 0,
                ],
            )
        except (RedisError, TimeoutError):
            logger.warning("Could not reach Redis for the event stream slots; the stream goes on uncounted", step=step)
            return True
        return int(slot_held) == 1
