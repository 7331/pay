from collections.abc import Iterator, Sequence

from pay_7331.deposit_addresses.deposit_address_requests import DepositAddressRequests
from pay_7331.models import DepositAddress, Page
from pay_7331.transport.http_transport import HTTPTransport


class DepositAddresses:
    """``pay.deposit_addresses``: a permanent address for each customer, to top up a balance as often as they like."""

    def __init__(self, transport: HTTPTransport) -> None:
        self.transport = transport
        self.requests = DepositAddressRequests()

    def create(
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
        return self.transport.send(
            self.requests.create(
                customer_reference=customer_reference,
                chain_id=chain_id,
                asset_symbols=asset_symbols,
                allow_contract_destination=allow_contract_destination,
            ),
            response_model=DepositAddress,
        )

    def get(self, deposit_address_id: str) -> DepositAddress:
        """The address with its newest 100 payments."""
        return self.transport.send(self.requests.get(deposit_address_id), response_model=DepositAddress)

    def list(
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
        return self.transport.send(
            self.requests.list(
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
    ) -> Iterator[DepositAddress]:
        """Every address, newest first and without payments, one request a page."""
        cursor: str | None = None
        while True:
            page = self.list(
                customer_reference=customer_reference,
                customer_reference_prefix=customer_reference_prefix,
                chain_id=chain_id,
                limit=page_size,
                cursor=cursor,
            )
            yield from page.items
            if page.next_cursor is None:
                return
            cursor = page.next_cursor
