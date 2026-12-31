from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from datetime import datetime
import sys

import httpx
from pydantic import JsonValue, SecretStr

from pay_7331.api_protocol import APIProtocol, ResponseType
from pay_7331.configuration import DEFAULT_TIMEOUT_SECONDS, PRODUCTION_BASE_URL
from pay_7331.enums import InvoiceStatus, ScheduleInterval
from pay_7331.models import (
    AcceptedAssets,
    Amount,
    CreateDepositAddressBody,
    CreateInvoiceBody,
    CreatePaymentLinkBody,
    CreateScheduleBody,
    DepositAddress,
    DepositAddressListQuery,
    Event,
    Invoice,
    InvoiceExportQuery,
    InvoiceListQuery,
    ItemType,
    ListedChain,
    Page,
    PageQuery,
    PaymentLink,
    PriceBody,
    PriceInput,
    Rate,
    RequestFields,
    Schedule,
)

if sys.version_info >= (3, 11):
    from typing import Self
else:
    from typing_extensions import Self


class AsyncHTTPTransport:
    """``HTTPTransport`` over ``httpx.AsyncClient``."""

    def __init__(self, api_protocol: APIProtocol, *, http_client: httpx.AsyncClient) -> None:
        self.api_protocol = api_protocol
        self.http_client = http_client

    async def send(
        self,
        method: str,
        *,
        path: tuple[str, ...],
        query: RequestFields | None = None,
        body: RequestFields | None = None,
        response_model: type[ResponseType],
    ) -> ResponseType:
        response = await self.send_request(method, path=path, query=query, body=body, stream=False)
        return self.api_protocol.read_response(response, response_model=response_model)

    async def iterate_items(
        self, read_page: Callable[[str | None], Awaitable[Page[ItemType]]]
    ) -> AsyncIterator[ItemType]:
        """Every item of a list, one request a page; ``read_page`` takes the page's cursor."""
        cursor: str | None = None
        while True:
            page = await read_page(cursor)
            for item in page.items:
                yield item
            if page.next_cursor is None:
                return
            cursor = page.next_cursor

    async def stream_csv(self, path: tuple[str, ...], *, query: RequestFields) -> AsyncIterator[bytes]:
        try:
            async with aclosing(
                await self.send_request("GET", path=path, query=query, body=None, stream=True)
            ) as response:
                if not response.is_success:
                    await response.aread()
                    self.api_protocol.raise_for_status(response)
                self.api_protocol.require_csv(response)
                async for chunk in response.aiter_bytes():
                    yield chunk
                return
        except httpx.RequestError as error:
            connection_error = self.api_protocol.detach_connection_error(error)
        raise connection_error

    async def send_request(
        self,
        method: str,
        *,
        path: tuple[str, ...],
        query: RequestFields | None,
        body: RequestFields | None,
        stream: bool,
    ) -> httpx.Response:
        """The answer. Once sent, the request loses its token: every httpx error and response keeps the request."""
        http_request = self.api_protocol.build_http_request(
            method, path=path, query=query, body=body, http_client=self.http_client
        )
        try:
            # Whatever a caller's own client is set to: the bearer token signs the request, and a redirect is an error.
            return await self.http_client.send(http_request, stream=stream, auth=None, follow_redirects=False)
        except httpx.RequestError as error:
            connection_error = self.api_protocol.detach_connection_error(error)
        finally:
            http_request.headers.pop("Authorization", None)
        raise connection_error


class AsyncInvoices:
    """``pay.invoices``: one order, one invoice, one payment."""

    def __init__(self, transport: AsyncHTTPTransport) -> None:
        self.transport = transport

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
        ``return_url``: where the page links back to before paying (and after paying when ``success_url`` is absent).
        ``success_url``: where the page links after paying.
        ``callback_url``: gets this invoice's events too, signed like your webhook, which must be set.
        ``allow_contract_destination``: needed when ``destination_address`` is a contract, such as a Safe."""
        return await self.transport.send(
            "POST",
            path=("invoices",),
            body=CreateInvoiceBody(
                price=PriceBody.model_validate(price),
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
        return await self.transport.send("GET", path=("invoices", invoice_id), response_model=Invoice)

    async def find_by_order_id(self, order_id: str) -> Invoice | None:
        """The invoice made with exactly this ``order_id``, or None: after a create whose answer was lost, this says
        whether it was made."""
        page = await self.transport.send(
            "GET",
            path=("invoices",),
            query=InvoiceListQuery(order_id=order_id),
            response_model=Page[Invoice],
        )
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
            "GET",
            path=("invoices",),
            query=InvoiceListQuery(
                status=status, order_id_prefix=order_id_prefix, paid_from=paid_from, limit=limit, cursor=cursor
            ),
            response_model=Page[Invoice],
        )

    def iterate(
        self,
        *,
        status: InvoiceStatus | str | None = None,
        order_id_prefix: str | None = None,
        paid_from: datetime | None = None,
        page_size: int | None = None,
    ) -> AsyncIterator[Invoice]:
        """Every invoice, newest first, one request a page."""
        return self.transport.iterate_items(
            lambda cursor: self.list(
                status=status, order_id_prefix=order_id_prefix, paid_from=paid_from, limit=page_size, cursor=cursor
            )
        )

    async def cancel(self, invoice_id: str) -> Invoice:
        """Close an invoice that got no money; a 400 ``invoice_has_payment`` once it did. See ``invoice_checker.is_cancellable``."""
        return await self.transport.send("POST", path=("invoices", invoice_id, "cancel"), response_model=Invoice)

    async def accept_partial_payment(self, invoice_id: str) -> Invoice:
        """Take what an ``underpaid`` invoice received as payment in full: it becomes ``paid``."""
        return await self.transport.send(
            "POST", path=("invoices", invoice_id, "accept-partial-payment"), response_model=Invoice
        )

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
            path=("invoices", "export.csv"),
            query=InvoiceExportQuery(status=status, created_from=created_from, created_before=created_before),
        )


class AsyncPaymentLinks:
    """``pay.payment_links``: one link that a set number of customers pay."""

    def __init__(self, transport: AsyncHTTPTransport) -> None:
        self.transport = transport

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
            "POST",
            path=("payment-links",),
            body=CreatePaymentLinkBody(
                price=PriceBody.model_validate(price),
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
        return await self.transport.send("GET", path=("payment-links", payment_link_id), response_model=PaymentLink)

    async def list(self, *, limit: int | None = None, cursor: str | None = None) -> Page[PaymentLink]:
        """One page, newest first: ``limit`` is 1 to 200, 50 when left out. ``iterate`` walks every page."""
        return await self.transport.send(
            "GET",
            path=("payment-links",),
            query=PageQuery(limit=limit, cursor=cursor),
            response_model=Page[PaymentLink],
        )

    def iterate(self, *, page_size: int | None = None) -> AsyncIterator[PaymentLink]:
        """Every link, newest first, one request a page."""
        return self.transport.iterate_items(lambda cursor: self.list(limit=page_size, cursor=cursor))

    async def list_invoices(
        self, payment_link_id: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[Invoice]:
        """One page of the invoices customers made from the link, newest first."""
        return await self.transport.send(
            "GET",
            path=("payment-links", payment_link_id, "invoices"),
            query=PageQuery(limit=limit, cursor=cursor),
            response_model=Page[Invoice],
        )

    def iterate_invoices(self, payment_link_id: str, *, page_size: int | None = None) -> AsyncIterator[Invoice]:
        """Every invoice customers made from the link, newest first, one request a page."""
        return self.transport.iterate_items(
            lambda cursor: self.list_invoices(payment_link_id, limit=page_size, cursor=cursor)
        )

    async def close(self, payment_link_id: str) -> PaymentLink:
        """Take no more customers; the invoices already made run their course."""
        return await self.transport.send(
            "POST", path=("payment-links", payment_link_id, "close"), response_model=PaymentLink
        )


class AsyncDepositAddresses:
    """``pay.deposit_addresses``: a permanent address for each customer, to top up a balance as often as they like."""

    def __init__(self, transport: AsyncHTTPTransport) -> None:
        self.transport = transport

    async def create(
        self,
        *,
        customer_reference: str,
        chain_id: str | None = None,
        asset_symbols: Sequence[str] | None = None,
        allow_contract_destination: bool = False,
    ) -> DepositAddress:
        """The customer's address on one network. Safe to repeat: the same ``customer_reference`` and ``chain_id``
        answer the address already made.

        ``customer_reference``: your own id for the customer; letters, digits and ``_ . : @ + -``.
        ``chain_id``: an EVM network; the first of ``pay.chains.list()`` when left out.
        ``asset_symbols``: the coins it credits; your saved ones on that network when left out.
        ``allow_contract_destination``: needed when your payout address is a contract, such as a Safe."""
        return await self.transport.send(
            "POST",
            path=("deposit-addresses",),
            body=CreateDepositAddressBody(
                customer_reference=customer_reference,
                chain_id=chain_id,
                asset_symbols=asset_symbols,
                allow_contract_destination=allow_contract_destination,
            ),
            response_model=DepositAddress,
        )

    async def get(self, deposit_address_id: str) -> DepositAddress:
        """The address with its newest 100 payments."""
        return await self.transport.send(
            "GET", path=("deposit-addresses", deposit_address_id), response_model=DepositAddress
        )

    async def list(
        self,
        *,
        customer_reference: str | None = None,
        customer_reference_prefix: str | None = None,
        chain_id: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[DepositAddress]:
        """One page, newest first and without payments: ``limit`` is 1 to 200, 50 when left out. Give
        ``customer_reference`` or ``customer_reference_prefix``, not both. ``iterate`` walks every page."""
        return await self.transport.send(
            "GET",
            path=("deposit-addresses",),
            query=DepositAddressListQuery(
                customer_reference=customer_reference,
                customer_reference_prefix=customer_reference_prefix,
                chain_id=chain_id,
                limit=limit,
                cursor=cursor,
            ),
            response_model=Page[DepositAddress],
        )

    def iterate(
        self,
        *,
        customer_reference: str | None = None,
        customer_reference_prefix: str | None = None,
        chain_id: str | None = None,
        page_size: int | None = None,
    ) -> AsyncIterator[DepositAddress]:
        """Every address, newest first and without payments, one request a page."""
        return self.transport.iterate_items(
            lambda cursor: self.list(
                customer_reference=customer_reference,
                customer_reference_prefix=customer_reference_prefix,
                chain_id=chain_id,
                limit=page_size,
                cursor=cursor,
            )
        )


class AsyncSchedules:
    """``pay.schedules``: an invoice every day, week or month. Each one arrives as a ``schedule.invoice_created``
    webhook, and your server sends its ``url`` to the customer."""

    def __init__(self, transport: AsyncHTTPTransport) -> None:
        self.transport = transport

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
            "POST",
            path=("schedules",),
            body=CreateScheduleBody(
                price=PriceBody.model_validate(price),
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
        return await self.transport.send("GET", path=("schedules", schedule_id), response_model=Schedule)

    async def list(self, *, limit: int | None = None, cursor: str | None = None) -> Page[Schedule]:
        """One page, newest first: ``limit`` is 1 to 200, 50 when left out. ``iterate`` walks every page."""
        return await self.transport.send(
            "GET", path=("schedules",), query=PageQuery(limit=limit, cursor=cursor), response_model=Page[Schedule]
        )

    def iterate(self, *, page_size: int | None = None) -> AsyncIterator[Schedule]:
        """Every schedule, newest first, one request a page."""
        return self.transport.iterate_items(lambda cursor: self.list(limit=page_size, cursor=cursor))

    async def list_invoices(
        self, schedule_id: str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[Invoice]:
        """One page of the invoices the schedule made, newest period first."""
        return await self.transport.send(
            "GET",
            path=("schedules", schedule_id, "invoices"),
            query=PageQuery(limit=limit, cursor=cursor),
            response_model=Page[Invoice],
        )

    def iterate_invoices(self, schedule_id: str, *, page_size: int | None = None) -> AsyncIterator[Invoice]:
        """Every invoice the schedule made, newest period first, one request a page."""
        return self.transport.iterate_items(
            lambda cursor: self.list_invoices(schedule_id, limit=page_size, cursor=cursor)
        )

    async def pause(self, schedule_id: str) -> Schedule:
        """Make no invoices until resumed; a period that starts meanwhile is never billed."""
        return await self.transport.send("POST", path=("schedules", schedule_id, "pause"), response_model=Schedule)

    async def resume(self, schedule_id: str) -> Schedule:
        """Bill again from the next period to start."""
        return await self.transport.send("POST", path=("schedules", schedule_id, "resume"), response_model=Schedule)

    async def cancel(self, schedule_id: str) -> Schedule:
        """End it for good; the invoices already made run their course."""
        return await self.transport.send("POST", path=("schedules", schedule_id, "cancel"), response_model=Schedule)


class AsyncEvents:
    """``pay.events``: the events your webhook gets, to catch up on what it missed."""

    def __init__(self, transport: AsyncHTTPTransport) -> None:
        self.transport = transport

    async def list(self, *, limit: int | None = None, cursor: str | None = None) -> Page[Event]:
        """One page, newest first: ``limit`` is 1 to 200, 50 when left out. ``iterate`` walks every page."""
        return await self.transport.send(
            "GET",
            path=("events",),
            query=PageQuery(limit=limit, cursor=cursor),
            response_model=Page[Event],
        )

    def iterate(self, *, page_size: int | None = None) -> AsyncIterator[Event]:
        """Every event, newest first, one request a page."""
        return self.transport.iterate_items(lambda cursor: self.list(limit=page_size, cursor=cursor))


class AsyncChains:
    """``pay.chains``: the networks a new invoice can use, and their coins."""

    def __init__(self, transport: AsyncHTTPTransport) -> None:
        self.transport = transport

    async def list(self) -> Page[ListedChain]:
        """Every network at once."""
        return await self.transport.send("GET", path=("chains",), response_model=Page[ListedChain])


class AsyncRates:
    """``pay.rates``: what each coin is worth in USD and EUR now."""

    def __init__(self, transport: AsyncHTTPTransport) -> None:
        self.transport = transport

    async def list(self) -> Page[Rate]:
        """Every coin on every network at once."""
        return await self.transport.send("GET", path=("rates",), response_model=Page[Rate])


class AsyncPayClient:
    """The pay-7331 API as your account, for asyncio: ``PayClient`` with ``await``.

    One client serves a whole event loop. Close it with ``await pay.close()``, or use it in an ``async with`` block.

    ``api_token``: the ``pay_tok_...`` token made in Settings. The SDK reads no environment variable.
    ``base_url``: your own server's address, when you run one; it has its own accounts and tokens.
    ``timeout``: seconds to wait for a connection and for each read and write, 30 when left out.
    ``http_client``: your own client, for a proxy or other settings. It keeps its own timeouts unless you give
    ``timeout``, and it stays open: closing it is up to you."""

    def __init__(
        self,
        api_token: str | SecretStr,
        *,
        base_url: str = PRODUCTION_BASE_URL,
        timeout: float | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        api_protocol = APIProtocol(api_token, base_url=base_url, timeout=timeout)
        self.owns_http_client = http_client is None
        self.http_client = (
            http_client if http_client is not None else httpx.AsyncClient(timeout=DEFAULT_TIMEOUT_SECONDS)
        )
        transport = AsyncHTTPTransport(api_protocol, http_client=self.http_client)
        self.invoices = AsyncInvoices(transport)
        self.payment_links = AsyncPaymentLinks(transport)
        self.deposit_addresses = AsyncDepositAddresses(transport)
        self.schedules = AsyncSchedules(transport)
        self.events = AsyncEvents(transport)
        self.chains = AsyncChains(transport)
        self.rates = AsyncRates(transport)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exception_details: object) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the connections, unless the ``http_client`` is yours."""
        if self.owns_http_client:
            await self.http_client.aclose()
