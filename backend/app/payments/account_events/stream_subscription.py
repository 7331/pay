import asyncio
from contextlib import suppress

from app.payments.account_events.models import StreamedAccountEvent

# Events one connection may have waiting; a page that falls further behind is closed and reconnects.
SUBSCRIPTION_QUEUE_EVENT_COUNT = 1000


class AccountEventSubscription:
    """One open stream's queue. ``None`` in the queue, or ``closed``, ends the stream."""

    def __init__(self, *, account_id: int, account_session_id: int) -> None:
        self.account_id = account_id
        self.account_session_id = account_session_id
        self.queue: asyncio.Queue[StreamedAccountEvent | None] = asyncio.Queue(maxsize=SUBSCRIPTION_QUEUE_EVENT_COUNT)
        self.closed = False

    def queue_account_event(self, account_event: StreamedAccountEvent) -> bool:
        """False when the queue is full: the stream is closed instead."""
        try:
            self.queue.put_nowait(account_event)
        except asyncio.QueueFull:
            self.close()
            return False
        return True

    def close(self) -> None:
        self.closed = True
        # A waiting stream wakes on the None; a full queue's stream is not waiting and sees ``closed`` next.
        with suppress(asyncio.QueueFull):
            self.queue.put_nowait(None)
