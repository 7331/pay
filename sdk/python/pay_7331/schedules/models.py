from collections.abc import Mapping
from datetime import datetime

from pydantic import JsonValue

from pay_7331.invoices.models import PriceBody
from pay_7331.models import AcceptedAssets
from pay_7331.transport.models import RequestFields


class CreateScheduleBody(RequestFields):
    price: PriceBody
    interval: str
    starts_at: datetime | None
    ends_after_invoice_count: int | None
    ends_at: datetime | None
    order_id_prefix: str | None
    accepted_assets: AcceptedAssets | None
    destination_address: str | None
    allow_contract_destination: bool
    note: str | None
    metadata: Mapping[str, JsonValue] | None
    lifetime_seconds: int | None
    underpayment_tolerance_percent: str | None
    return_url: str | None
    success_url: str | None
    callback_url: str | None
