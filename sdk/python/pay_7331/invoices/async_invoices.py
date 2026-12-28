from collections.abc import AsyncIterator, Mapping
from datetime import datetime

from pydantic import JsonValue

from pay_7331.enums import InvoiceStatus
from pay_7331.invoices.invoice_requests import InvoiceRequests
from pay_7331.models import AcceptedAssets, Amount, Invoice, Page, PriceInput
from pay_7331.transport.async_http_transport import AsyncHTTPTransport


class AsyncInvoices:
    """``pay.invoices``: one order, one invoice, one payment."""

    def __init__(self, transport: AsyncHTTPTransport) -> None:
        self.transport = transport
        self.requests = InvoiceRequests()

    async def create(
        self,
        *,
        price: PriceInput,
        order_id: str | None = None,
        accepted_assets: AcceptedAssets | None = None,
        destination_address: str | None = None,
        allow_contract_destination: bool = False,
        note: str | None = None,
        metadata: Mapping[str, JsonValue] | None = None,
        lifetime_seconds: int | None = None,
        underpayment_tolerance_percent: Amount | None = None,
        underpaid_open_until: datetime | None = None,
        return_url: str | None = None,
        success_url: str | None = None,
        callback_url: str | None = None,
        replace_expired: bool = False,
    ) -> Invoice:
        """Make an invoice; send the customer to its ``url``. With an ``order_id`` this is safe to repeat: the same one
        answers the invoice already made. Everything left out takes your saved settings, on every EVM network.

        ``replace_expired``: with an ``order_id`` whose invoice expired unpaid, True makes a new one.
        ``price``: ``{"amount": "5", "currency": "USD"}``; USD, EUR or a coin's symbol. A price in a coin needs
        ``accepted_assets`` with exactly one network, such as ``{"polygon": ["USDC"]}`` for USDC.
        ``accepted_assets``: ``{"polygon": ["USDC", "POL"], "arbitrum": None}``; None is the network's default coins.
        ``metadata``: your own JSON, answered back here and in webhooks and never shown to the payer.
        ``lifetime_seconds``: how long the customer has to pay.
        ``underpayment_tolerance_percent``: how much less still counts as paid.
        ``underpaid_open_until``: when an underpaid invoice stops taking top-ups; never, when left out.
        ``return_url``, ``success_url``: where the page links back to, and where it links after paying.
        ``callback_url``: gets this invoice's events too, signed like your webhook, which must be set.
        ``allow_contract_destination``: needed when ``destination_address`` is a contract, such as a Safe."""
        return await self.transport.send(
            self.requests.create(
                price=price,
                order_id=order_id,
                accepted_assets=accepted_assets,
                destination_address=destination_address,
                allow_contract_destination=allow_contract_destination,
                note=note,
                metadata=metadata,
                lifetime_seconds=lifetime_seconds,
                underpayment_tolerance_percent=underpayment_tolerance_percent,
                underpaid_open_until=underpaid_open_until,
                return_url=return_url,
                success_url=success_url,
                callback_url=callback_url,
                replace_expired=replace_expired,
            ),
            response_model=Invoice,
        )

    async def get(self, invoice_id: str) -> Invoice:
        """The invoice as it is now."""
        return await self.transport.send(self.requests.get(invoice_id), response_model=Invoice)

    async def find_by_order_id(self, order_id: str) -> Invoice | None:
        """The invoice made with exactly this ``order_id``, or None: after a create whose answer was lost, this says
        whether it was made."""
        page = await self.transport.send(self.requests.find_by_order_id(order_id), response_model=Page[Invoice])
        return page.items[0] if page.items else None

    async def list(
        self,
        *,
        status: InvoiceStatus | str | None = None,
        order_id_prefix: str | None = None,
        paid_from: datetime | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[Invoice]:
        """One page, newest first: ``limit`` is 1 to 200, 50 when left out. ``iterate`` walks every page.
        ``paid_from`` leaves only invoices paid at that time or later."""
        return await self.transport.send(
            self.requests.list(
                status=status, order_id_prefix=order_id_prefix, paid_from=paid_from, limit=limit, cursor=cursor
            ),
            response_model=Page[Invoice],
        )

    async def iterate(
        self,
        *,
        status: InvoiceStatus | str | None = None,
        order_id_prefix: str | None = None,
        paid_from: datetime | None = None,
        page_size: int | None = None,
    ) -> AsyncIterator[Invoice]:
        """Every invoice, newest first, one request a page."""
        cursor: str | None = None
        while True:
            page = await self.list(
                status=status, order_id_prefix=order_id_prefix, paid_from=paid_from, limit=page_size, cursor=cursor
            )
            for invoice in page.items:
                yield invoice
            if page.next_cursor is None:
                return
            cursor = page.next_cursor

    async def cancel(self, invoice_id: str) -> Invoice:
        """Close an invoice that got no money; a 400 ``invoice_has_payment`` once it did. See ``InvoiceChecker.is_cancellable``."""
        return await self.transport.send(self.requests.cancel(invoice_id), response_model=Invoice)

    async def accept_partial_payment(self, invoice_id: str) -> Invoice:
        """Take what an ``underpaid`` invoice received as payment in full: it becomes ``paid``."""
        return await self.transport.send(self.requests.accept_partial_payment(invoice_id), response_model=Invoice)

    def export_csv(
        self,
        *,
        status: InvoiceStatus | str | None = None,
        created_from: datetime | None = None,
        created_before: datetime | None = None,
    ) -> AsyncIterator[bytes]:
        """Every invoice with its payments, sweeps and refunds as CSV, oldest first, in chunks as they arrive:
        ``async for chunk in pay.invoices.export_csv(): csv_file.write(chunk)``. ``created_from`` is included, ``created_before`` is not; a
        time without a zone is UTC."""
        return self.transport.stream_csv(
            self.requests.export_csv(status=status, created_from=created_from, created_before=created_before)
        )
