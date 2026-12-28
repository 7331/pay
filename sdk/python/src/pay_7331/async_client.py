import sys

import httpx
from pydantic import SecretStr

from pay_7331.chains.async_chains import AsyncChains
from pay_7331.deposit_addresses.async_deposit_addresses import AsyncDepositAddresses
from pay_7331.events.async_events import AsyncEvents
from pay_7331.invoices.async_invoices import AsyncInvoices
from pay_7331.payment_links.async_payment_links import AsyncPaymentLinks
from pay_7331.rates.async_rates import AsyncRates
from pay_7331.schedules.async_schedules import AsyncSchedules
from pay_7331.transport.api_protocol import PRODUCTION_BASE_URL, ApiProtocol
from pay_7331.transport.async_http_transport import AsyncHttpTransport

if sys.version_info >= (3, 11):
    from typing import Self
else:
    from typing_extensions import Self


class AsyncPayClient:
    """The pay-7331 API as your account, for asyncio: ``PayClient`` with ``await``.

    One client serves a whole event loop. Close it with ``await pay.close()``, or use it in an ``async with`` block.

    ``api_token``: the ``pay_tok_...`` token made in Settings. The SDK reads no environment variable.
    ``base_url``: ``SANDBOX_BASE_URL`` for the sandbox, which has its own accounts and tokens.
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
        api_protocol = ApiProtocol(api_token, base_url=base_url, timeout=timeout)
        self.owns_http_client = http_client is None
        self.http_client = http_client if http_client is not None else httpx.AsyncClient(timeout=30)
        transport = AsyncHttpTransport(api_protocol, http_client=self.http_client)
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
