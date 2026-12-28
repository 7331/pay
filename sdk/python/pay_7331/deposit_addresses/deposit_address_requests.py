from collections.abc import Sequence

from pay_7331.deposit_addresses.models import CreateDepositAddressBody, DepositAddressListQuery
from pay_7331.transport.models import APIRequest


class DepositAddressRequests:
    """The requests ``DepositAddresses`` and ``AsyncDepositAddresses`` send."""

    def create(
        self,
        *,
        customer_reference: str,
        chain_id: str | None,
        asset_symbols: Sequence[str] | None,
        allow_contract_destination: bool,
    ) -> APIRequest:
        return APIRequest(
            method="POST",
            path=("deposit-addresses",),
            body=CreateDepositAddressBody(
                customer_reference=customer_reference,
                chain_id=chain_id,
                asset_symbols=asset_symbols,
                allow_contract_destination=allow_contract_destination,
            ),
        )

    def get(self, deposit_address_id: str) -> APIRequest:
        return APIRequest(method="GET", path=("deposit-addresses", deposit_address_id))

    def list(
        self,
        *,
        customer_reference: str | None,
        customer_reference_prefix: str | None,
        chain_id: str | None,
        limit: int | None,
        cursor: str | None,
    ) -> APIRequest:
        return APIRequest(
            method="GET",
            path=("deposit-addresses",),
            query=DepositAddressListQuery(
                customer_reference=customer_reference,
                customer_reference_prefix=customer_reference_prefix,
                chain_id=chain_id,
                limit=limit,
                cursor=cursor,
            ),
        )
