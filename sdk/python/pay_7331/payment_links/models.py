from pay_7331.invoices.models import PriceBody
from pay_7331.models import AcceptedAssets
from pay_7331.transport.models import RequestFields


class CreatePaymentLinkBody(RequestFields):
    price: PriceBody
    quantity: int
    accepted_assets: AcceptedAssets | None
    destination_address: str | None
    allow_contract_destination: bool
    note: str | None
    lifetime_seconds: int | None
    underpayment_tolerance_percent: str | None
    return_url: str | None
