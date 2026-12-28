from collections.abc import AsyncIterator, Mapping
from datetime import datetime

from pydantic import JsonValue

from pay_7331.enums import ScheduleInterval
from pay_7331.models import AcceptedAssets, Amount, Invoice, Page, PriceInput, Schedule
from pay_7331.schedules.schedule_requests import ScheduleRequests
from pay_7331.transport.async_http_transport import AsyncHTTPTransport


class AsyncSchedules:
    """``pay.schedules``: an invoice every day, week or month. Each one arrives as a ``schedule.invoice_created``
    webhook, and your server sends its ``url`` to the customer."""

    def __init__(self, transport: AsyncHTTPTransport) -> None:
        self.transport = transport
        self.requests = ScheduleRequests()

    async def create(
        self,
        *,
        price: PriceInput,
        interval: ScheduleInterval | str,
        starts_at: datetime | None = None,
        ends_after_invoice_count: int | None = None,
        ends_at: datetime | None = None,
        order_id_prefix: str | None = None,
        accepted_assets: AcceptedAssets | None = None,
        destination_address: str | None = None,
        allow_contract_destination: bool = False,
        note: str | None = None,
        metadata: Mapping[str, JsonValue] | None = None,
        lifetime_seconds: int | None = None,
        underpayment_tolerance_percent: Amount | None = None,
        return_url: str | None = None,
        success_url: str | None = None,
        callback_url: str | None = None,
    ) -> Schedule:
        """Start billing ``price`` every ``interval``: ``daily``, ``weekly`` or ``monthly``.

        ``starts_at``: the first period's start; now when left out. A time without a zone is UTC.
        ``ends_after_invoice_count`` or ``ends_at``: when to stop; until cancelled when both are left out.
        ``order_id_prefix``: each invoice's ``order_id`` is this, a dash and its period's first day as YYYYMMDD; the
        schedule's id when left out. No two active or paused schedules can share one, so naming it also makes a repeat
        safe: the second create is a 400 ``order_id_prefix_used_by_schedule``.
        ``lifetime_seconds``: how long the customer has to pay each invoice; 12 hours when left out.

        The other arguments are each invoice's, as on ``pay.invoices.create``."""
        return await self.transport.send(
            self.requests.create(
                price=price,
                interval=interval,
                starts_at=starts_at,
                ends_after_invoice_count=ends_after_invoice_count,
                ends_at=ends_at,
                order_id_prefix=order_id_prefix,
                accepted_assets=accepted_assets,
                destination_address=destination_address,
                allow_contract_destination=allow_contract_destination,
                note=note,
                metadata=metadata,
                lifetime_seconds=lifetime_seconds,
                underpayment_tolerance_percent=underpayment_tolerance_percent,
                return_url=return_url,
                success_url=success_url,
                callback_url=callback_url,
            ),
            response_model=Schedule,
        )

    async def get(self, schedule_id: str) -> Schedule:
        return await self.transport.send(self.requests.get(schedule_id), response_model=Schedule)

    async def list(self, *, limit: int | None = None, cursor: str | None = None) -> Page[Schedule]:
        """One page, newest first: ``limit`` is 1 to 200, 50 when left out. ``iterate`` walks every page."""
        return await self.transport.send(self.requests.list(limit=limit, cursor=cursor), response_model=Page[Schedule])

    async def iterate(self, *, page_size: int | None = None) -> AsyncIterator[Schedule]:
        """Every schedule, newest first, one request a page."""
        cursor: str | None = None
        while True:
            page = await self.list(limit=page_size, cursor=cursor)
            for schedule in page.items:
                yield schedule
            if page.next_cursor is None:
                return
            cursor = page.next_cursor

    async def list_invoices(
        self, schedule_id: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[Invoice]:
        """One page of the invoices the schedule made, newest period first."""
        return await self.transport.send(
            self.requests.list_invoices(schedule_id, limit=limit, cursor=cursor), response_model=Page[Invoice]
        )

    async def iterate_invoices(self, schedule_id: str, *, page_size: int | None = None) -> AsyncIterator[Invoice]:
        """Every invoice the schedule made, newest period first, one request a page."""
        cursor: str | None = None
        while True:
            page = await self.list_invoices(schedule_id, limit=page_size, cursor=cursor)
            for invoice in page.items:
                yield invoice
            if page.next_cursor is None:
                return
            cursor = page.next_cursor

    async def pause(self, schedule_id: str) -> Schedule:
        """Make no invoices until resumed; a period that starts meanwhile is never billed."""
        return await self.transport.send(self.requests.pause(schedule_id), response_model=Schedule)

    async def resume(self, schedule_id: str) -> Schedule:
        """Bill again from the next period to start."""
        return await self.transport.send(self.requests.resume(schedule_id), response_model=Schedule)

    async def cancel(self, schedule_id: str) -> Schedule:
        """End it for good; the invoices already made run their course."""
        return await self.transport.send(self.requests.cancel(schedule_id), response_model=Schedule)
