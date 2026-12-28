import sys

import httpx
from pydantic import SecretStr

from pay_7331.chains.chains import Chains
from pay_7331.deposit_addresses.deposit_addresses import DepositAddresses
from pay_7331.events.events import Events
from pay_7331.invoices.invoices import Invoices
from pay_7331.payment_links.payment_links import PaymentLinks
from pay_7331.rates.rates import Rates
from pay_7331.schedules.schedules import Schedules
from pay_7331.transport.api_protocol import PRODUCTION_BASE_URL, ApiProtocol
from pay_7331.transport.http_transport import HttpTransport

if sys.version_info >= (3, 11):
    from typing import Self
else:
    from typing_extensions import Self


class PayClient:
    """The pay-7331 API as your account; ``AsyncPayClient`` is the same with ``await``.

    One client serves a whole process and its threads. Close it with ``close()``, or use it in a ``with`` block.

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
        http_client: httpx.Client | None = None,
    ) -> None:
        api_protocol = ApiProtocol(api_token, base_url=base_url, timeout=timeout)
        self.owns_http_client = http_client is None
        self.http_client = http_client if http_client is not None else httpx.Client(timeout=30)
        transport = HttpTransport(api_protocol, http_client=self.http_client)
        self.invoices = Invoices(transport)
        self.payment_links = PaymentLinks(transport)
        self.deposit_addresses = DepositAddresses(transport)
        self.schedules = Schedules(transport)
        self.events = Events(transport)
        self.chains = Chains(transport)
        self.rates = Rates(transport)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exception_details: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the connections, unless the ``http_client`` is yours."""
        if self.owns_http_client:
            self.http_client.close()
