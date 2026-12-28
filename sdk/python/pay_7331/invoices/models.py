from collections.abc import Mapping
from datetime import datetime

from pydantic import JsonValue

from pay_7331.models import AcceptedAssets
from pay_7331.transport.models import PageQuery, RequestFields


class PriceBody(RequestFields):
    amount: str
    currency: str


class CreateInvoiceBody(RequestFields):
    price: PriceBody
    order_id: str | None
    accepted_assets: AcceptedAssets | None
    destination_address: str | None
    allow_contract_destination: bool
    note: str | None
    metadata: Mapping[str, JsonValue] | None
    lifetime_seconds: int | None
    underpayment_tolerance_percent: str | None
    underpaid_open_until: datetime | None
    return_url: str | None
    success_url: str | None
    callback_url: str | None
    replace_expired: bool


class InvoiceListQuery(PageQuery):
    status: str | None
    order_id_prefix: str | None
    paid_from: datetime | None


class InvoiceByOrderIDQuery(RequestFields):
    order_id: str


class InvoiceExportQuery(RequestFields):
    status: str | None
    created_from: datetime | None
    created_before: datetime | None
