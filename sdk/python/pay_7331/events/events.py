from collections.abc import Iterator

from pay_7331.models import Event, Page
from pay_7331.transport.http_transport import HTTPTransport
from pay_7331.transport.models import APIRequest, PageQuery


class Events:
    """``pay.events``: the events your webhook gets, to catch up on what it missed."""

    def __init__(self, transport: HTTPTransport) -> None:
        self.transport = transport

    def list(self, *, limit: int | None = None, cursor: str | None = None) -> Page[Event]:
        """One page, newest first: ``limit`` is 1 to 200, 50 when left out. ``iterate`` walks every page."""
        return self.transport.send(
            APIRequest(method="GET", path=("events",), query=PageQuery(limit=limit, cursor=cursor)),
            response_model=Page[Event],
        )

    def iterate(self, *, page_size: int | None = None) -> Iterator[Event]:
        """Every event, newest first, one request a page."""
        cursor: str | None = None
        while True:
            page = self.list(limit=page_size, cursor=cursor)
            yield from page.items
            if page.next_cursor is None:
                return
            cursor = page.next_cursor
