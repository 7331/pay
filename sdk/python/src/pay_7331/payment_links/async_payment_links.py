from collections.abc import AsyncIterator

from pay_7331.models import AcceptedAssets, Amount, Invoice, Page, PaymentLink, PriceInput
from pay_7331.payment_links.payment_link_requests import PaymentLinkRequests
from pay_7331.transport.async_http_transport import AsyncHttpTransport


class AsyncPaymentLinks:
    """``pay.payment_links``: one link that a set number of customers pay."""

    def __init__(self, transport: AsyncHttpTransport) -> None:
        self.transport = transport
        self.requests = PaymentLinkRequests()

    async def create(
        self,
        *,
        price: PriceInput,
        quantity: int,
        accepted_assets: AcceptedAssets | None = None,
        destination_address: str | None = None,
        allow_contract_destination: bool = False,
        note: str | None = None,
        lifetime_seconds: int | None = None,
        underpayment_tolerance_percent: Amount | None = None,
        return_url: str | None = None,
    ) -> PaymentLink:
        """Make a link that up to ``quantity`` (1 to 1000) customers pay ``price`` each, in USD or EUR. The other
        arguments are each invoice's, as on ``pay.invoices.create``. Repeating this makes a second link."""
        return await self.transport.send(
            self.requests.create(
                price=price,
                quantity=quantity,
                accepted_assets=accepted_assets,
                destination_address=destination_address,
                allow_contract_destination=allow_contract_destination,
                note=note,
                lifetime_seconds=lifetime_seconds,
                underpayment_tolerance_percent=underpayment_tolerance_percent,
                return_url=return_url,
            ),
            response_model=PaymentLink,
        )

    async def get(self, payment_link_id: str) -> PaymentLink:
        return await self.transport.send(self.requests.get(payment_link_id), response_model=PaymentLink)

    async def list(self, *, limit: int | None = None, cursor: str | None = None) -> Page[PaymentLink]:
        """One page, newest first: ``limit`` is 1 to 200, 50 when left out. ``iterate`` walks every page."""
        return await self.transport.send(
            self.requests.list(limit=limit, cursor=cursor), response_model=Page[PaymentLink]
        )

    async def iterate(self, *, page_size: int | None = None) -> AsyncIterator[PaymentLink]:
        """Every link, newest first, one request a page."""
        cursor: str | None = None
        while True:
            page = await self.list(limit=page_size, cursor=cursor)
            for payment_link in page.items:
                yield payment_link
            if page.next_cursor is None:
                return
            cursor = page.next_cursor

    async def list_invoices(
        self, payment_link_id: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[Invoice]:
        """One page of the invoices customers made from the link, newest first."""
        return await self.transport.send(
            self.requests.list_invoices(payment_link_id, limit=limit, cursor=cursor), response_model=Page[Invoice]
        )

    async def iterate_invoices(self, payment_link_id: str, *, page_size: int | None = None) -> AsyncIterator[Invoice]:
        """Every invoice customers made from the link, newest first, one request a page."""
        cursor: str | None = None
        while True:
            page = await self.list_invoices(payment_link_id, limit=page_size, cursor=cursor)
            for invoice in page.items:
                yield invoice
            if page.next_cursor is None:
                return
            cursor = page.next_cursor

    async def close(self, payment_link_id: str) -> PaymentLink:
        """Take no more customers; the invoices already made run their course."""
        return await self.transport.send(self.requests.close(payment_link_id), response_model=PaymentLink)
