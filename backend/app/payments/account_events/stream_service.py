"""Feeds every open event stream of this process from one shared poller, and caps open streams per session in Redis.
We poll because Postgres loses a NOTIFY while nobody listens, so the same catch-up read would be needed anyway
(https://www.postgresql.org/docs/current/sql-notify.html). An event can be saved after one with a higher id, so each
read goes back ``late_commit_window`` and skips what was already sent."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from http import HTTPStatus
import secrets

from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError
import structlog

from app.infrastructure.postgres.client import SessionFactory
from app.infrastructure.redis.client import build_redis_key
from app.payments.account_events.models import AccountEventResponse, AccountEventsCaughtUpResponse
from app.payments.account_events.repository import AccountEventRepository
from app.payments.account_events.service import ACCOUNT_EVENT_PUBLIC_ID_PATTERN, present_account_event
from app.payments.account_events.tables import AccountEvent
from app.payments.accounts.models import AccountAccess
from app.payments.accounts.service import AccountService
from app.payments.chains.service import ChainsService
from app.shared.enums import RequestErrorCode

logger = structlog.get_logger(__name__)


class StreamSlotStep(StrEnum):
    CLAIM = "claim"
    RENEW = "renew"


class AccountEventStreamService:
    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        redis: Redis,
        public_base_url: str,
        chains_service: ChainsService,
        events_per_poll: int = 200,
        # Ids are taken at insert and committed later, so a lower id can appear after a higher one was sent: every read
        # re-reads this window and skips what it already sent.
        late_commit_window: timedelta = timedelta(minutes=2),
    ) -> None:
        self.session_factory = session_factory
        self.redis = redis
        self.events_per_poll = events_per_poll
        self.late_commit_window = late_commit_window
        # KEYS[1] = the session's sorted set. ARGV: [1] the stream's slot id, [2] lease (ms), [3] most open streams,
        # [4] 1 to claim a slot (not past the cap), 0 to renew one (re-added if it lapsed). Returns 1 when the slot is
        # held, else 0.
        # library: no one command drops lapsed leases, counts the rest up to the cap and adds one with its own lease.
        # `increx` counts up to a cap, but with one expiry for the whole count: a crashed stream would not free its slot.
        self.slot_script = redis.register_script("""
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
        """)
        self.public_base_url = public_base_url
        self.chains_service = chains_service
        # One queue per open stream; shutting it down ends the stream.
        self.account_access_by_queue: dict[asyncio.Queue[AccountEvent], AccountAccess] = {}
        self.subscriber_present = asyncio.Event()
        # None while idle: the first pass after starts from the newest id.
        self.cursor_event_id: int | None = None
        # Ids the poller handed out, with their creation times, kept for the late-commit window.
        self.queued_event_times: dict[int, datetime] = {}

    def build_stream_slots_key(self, account_session_id: int) -> str:
        return build_redis_key("account_events", "v1", "stream_slots", account_session_id)

    @asynccontextmanager
    async def hold_stream_slot(self, account_session_id: int) -> AsyncGenerator[None]:
        """One of the session's stream slots, renewed until the stream closes; 429 when all are held. When Redis is
        down the stream opens anyway, since the cap only stops abuse and ``/activity`` must keep working."""
        stream_slot_id = secrets.token_hex(16)
        if not await self.run_slot_script(account_session_id, stream_slot_id=stream_slot_id, step=StreamSlotStep.CLAIM):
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
            await asyncio.sleep(20)
            await self.run_slot_script(account_session_id, stream_slot_id=stream_slot_id, step=StreamSlotStep.RENEW)

    async def release_stream_slot(self, account_session_id: int, *, stream_slot_id: str) -> None:
        try:
            await self.redis.zrem(self.build_stream_slots_key(account_session_id), stream_slot_id)
        except RedisError, TimeoutError:
            logger.warning(
                "Could not reach Redis to free an event stream slot; it frees itself when its lease ends",
                step="release",
            )

    async def run_slot_script(self, account_session_id: int, *, stream_slot_id: str, step: StreamSlotStep) -> bool:
        try:
            slot_held = await self.slot_script(
                keys=[self.build_stream_slots_key(account_session_id)],
                args=[
                    stream_slot_id,
                    # The lease outlives two missed renewals (one every 20 s).
                    60 * 1000,
                    # Most streams one session may have open.
                    3,
                    1 if step is StreamSlotStep.CLAIM else 0,
                ],
            )
        except RedisError, TimeoutError:
            logger.warning(
                "Could not reach Redis for the event stream slots; the stream goes on uncounted", step=step.value
            )
            return True
        return int(slot_held) == 1

    @asynccontextmanager
    async def subscribe_account(self, account_access: AccountAccess) -> AsyncGenerator[asyncio.Queue[AccountEvent]]:
        # Events one connection may have waiting; a page that falls further behind is closed and reconnects.
        queue: asyncio.Queue[AccountEvent] = asyncio.Queue(maxsize=1000)
        self.account_access_by_queue[queue] = account_access
        self.subscriber_present.set()
        try:
            yield queue
        finally:
            self.end_stream(queue)

    def end_stream(self, queue: asyncio.Queue[AccountEvent]) -> None:
        queue.shutdown(immediate=True)
        self.account_access_by_queue.pop(queue, None)
        if not self.account_access_by_queue:
            self.subscriber_present.clear()

    async def poll_subscribed_account_events(self) -> None:
        """One pass of the shared poller; with no subscriber it first waits for one, querying nothing."""
        if not self.account_access_by_queue:
            self.cursor_event_id = None
            self.queued_event_times = {}
            await self.subscriber_present.wait()
        open_streams = list(self.account_access_by_queue.items())
        window_start = datetime.now(UTC) - self.late_commit_window
        new_events: list[AccountEvent] = []
        async with self.session_factory() as session, session.begin():
            account_service = AccountService(
                session, public_base_url=self.public_base_url, chains_service=self.chains_service
            )
            account_id_by_live_session_id = await account_service.find_live_session_account_ids(
                sorted({account_access.account_session_id for _, account_access in open_streams})
            )
            for queue, account_access in open_streams:
                if account_id_by_live_session_id.get(account_access.account_session_id) != account_access.account_id:
                    self.end_stream(queue)
            if not (
                account_ids := sorted(
                    {account_access.account_id for account_access in self.account_access_by_queue.values()}
                )
            ):
                return
            repository = AccountEventRepository(session=session)
            if (cursor_event_id := self.cursor_event_id) is None:
                cursor_event_id = await repository.find_latest_account_event_id()
            after_page_event_id = 0
            while True:
                page = await repository.list_events_of_accounts_after(
                    account_ids,
                    after_event_id=cursor_event_id,
                    created_since=window_start,
                    after_page_event_id=after_page_event_id,
                    limit=self.events_per_poll,
                )
                new_events.extend(page)
                if len(page) < self.events_per_poll:
                    break
                after_page_event_id = page[-1].id
        for account_event in new_events:
            if account_event.id in self.queued_event_times:
                continue
            self.queued_event_times[account_event.id] = account_event.created_at
            cursor_event_id = max(cursor_event_id, account_event.id)
            self.queue_account_event(account_event)
        self.cursor_event_id = cursor_event_id
        self.queued_event_times = {
            event_id: created_at
            for event_id, created_at in self.queued_event_times.items()
            if created_at >= window_start
        }

    def queue_account_event(self, account_event: AccountEvent) -> None:
        for queue, account_access in list(self.account_access_by_queue.items()):
            if account_access.account_id != account_event.account_id:
                continue
            try:
                queue.put_nowait(account_event)
            except asyncio.QueueFull:
                logger.warning(
                    "An event stream fell too far behind and was closed; its page reconnects with Last-Event-ID",
                    account_id=account_access.account_id,
                    queued_event_count=queue.qsize(),
                )
                self.end_stream(queue)

    async def read_account_events_after(
        self, account_id: int, *, after_event_id: int, created_since: datetime | None
    ) -> list[AccountEvent]:
        async with self.session_factory() as session, session.begin():
            return await AccountEventRepository(session=session).list_account_events_after(
                account_id, after_event_id=after_event_id, created_since=created_since, limit=self.events_per_poll
            )

    async def read_stream_backlog(
        self, account_id: int, *, last_event_public_id: str | None
    ) -> tuple[int | None, list[AccountEvent], bool]:
        """The internal id a reconnect resumes after (None: not one of this account's events), what the connection
        sends before ``caught_up``, and whether more pages of it wait."""
        last_event_id: int | None = None
        if last_event_public_id is not None:
            # A tab from before random ids resends its numeric id: caught up at once, so no burst of old toasts.
            if not ACCOUNT_EVENT_PUBLIC_ID_PATTERN.fullmatch(last_event_public_id):
                return None, [], False
            async with self.session_factory() as session, session.begin():
                last_event_id = await AccountEventRepository(session=session).find_account_event_id_by_public_id(
                    account_id, public_id=last_event_public_id
                )
        if last_event_id is None:
            async with self.session_factory() as session, session.begin():
                latest_events = await AccountEventRepository(session=session).list_latest_account_events(
                    account_id, limit=50
                )
            return None, latest_events, True
        page = await self.read_account_events_after(
            account_id, after_event_id=last_event_id, created_since=datetime.now(UTC) - self.late_commit_window
        )
        return last_event_id, page, len(page) == self.events_per_poll

    async def follow_account_events(
        self, account_access: AccountAccess, *, last_event_public_id: str | None
    ) -> AsyncIterator[AccountEventResponse | AccountEventsCaughtUpResponse]:
        """The account's latest events (or those after ``Last-Event-ID`` on a reconnect), a caught-up marker, then
        new events until the client leaves, its session stops being valid or it falls too far behind. Ids are
        compared by the internal key; only public ids are sent."""
        account_id = account_access.account_id
        async with self.subscribe_account(account_access) as queue:
            last_event_id, backlog, more_backlog_waiting = await self.read_stream_backlog(
                account_id, last_event_public_id=last_event_public_id
            )
            sent_event_times: dict[int, datetime] = {}
            # After the latest events, the first page read re-reads the late-commit window; after a reconnect's
            # backlog, which read it, none.
            cursor_event_id, cursor_event_public_id, created_since = (
                (0, None, datetime.now(UTC) - self.late_commit_window)
                if last_event_id is None
                else (last_event_id, last_event_public_id, None)
            )
            for account_event in backlog:
                sent_event_times[account_event.id] = account_event.created_at
                if account_event.id > cursor_event_id:
                    cursor_event_id, cursor_event_public_id = account_event.id, account_event.public_id
                yield present_account_event(account_event)
            yield AccountEventsCaughtUpResponse(latest_event_id=cursor_event_public_id)
            # The rest a page at a time, as the per-connection poll read them: after the latest events, its first
            # read (the late-commit window included); after a full reconnect page, the pages past it.
            while more_backlog_waiting:
                page = await self.read_account_events_after(
                    account_id, after_event_id=cursor_event_id, created_since=created_since
                )
                created_since = None
                for account_event in page:
                    if account_event.id in sent_event_times:
                        continue
                    sent_event_times[account_event.id] = account_event.created_at
                    cursor_event_id = max(cursor_event_id, account_event.id)
                    yield present_account_event(account_event)
                more_backlog_waiting = len(page) == self.events_per_poll
            while True:
                try:
                    account_event = await queue.get()
                except asyncio.QueueShutDown:
                    return
                window_start = datetime.now(UTC) - self.late_commit_window
                sent_event_times = {
                    event_id: created_at
                    for event_id, created_at in sent_event_times.items()
                    if created_at >= window_start
                }
                if account_event.id in sent_event_times or (
                    account_event.id <= cursor_event_id and account_event.created_at < window_start
                ):
                    continue
                sent_event_times[account_event.id] = account_event.created_at
                cursor_event_id = max(cursor_event_id, account_event.id)
                yield present_account_event(account_event)
