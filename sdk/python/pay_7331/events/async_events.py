from collections.abc import AsyncIterator

from pay_7331.models import Event, Page
from pay_7331.transport.async_http_transport import AsyncHTTPTransport
from pay_7331.transport.models import APIRequest, PageQuery


class AsyncEvents:
    """``pay.events``: the events your webhook gets, to catch up on what it missed."""

    def __init__(self, transport: AsyncHTTPTransport) -> None:
        self.transport = transport

    async def list(self, *, limit: int | None = None, cursor: str | None = None) -> Page[Event]:
        """One page, newest first: ``limit`` is 1 to 200, 50 when left out. ``iterate`` walks every page."""
        return await self.transport.send(
            APIRequest(method="GET", path=("events",), query=PageQuery(limit=limit, cursor=cursor)),
            response_model=Page[Event],
        )

    async def iterate(self, *, page_size: int | None = None) -> AsyncIterator[Event]:
        """Every event, newest first, one request a page."""
        cursor: str | None = None
        while True:
            page = await self.list(limit=page_size, cursor=cursor)
            for event in page.items:
                yield event
            if page.next_cursor is None:
                return
            cursor = page.next_cursor
