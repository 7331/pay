from collections.abc import Sequence

from pay_7331.transport.models import PageQuery, RequestFields


class CreateDepositAddressBody(RequestFields):
    customer_reference: str
    chain_id: str | None
    asset_symbols: Sequence[str] | None
    allow_contract_destination: bool


class DepositAddressListQuery(PageQuery):
    customer_reference: str | None
    customer_reference_prefix: str | None
    chain_id: str | None
