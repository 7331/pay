from collections.abc import Mapping
from datetime import datetime

from pydantic import JsonValue

from pay_7331.enums import InvoiceStatus
from pay_7331.invoices.models import CreateInvoiceBody, InvoiceByOrderIDQuery, InvoiceExportQuery, InvoiceListQuery
from pay_7331.invoices.price_body_builder import PriceBodyBuilder
from pay_7331.models import AcceptedAssets, Amount, PriceInput
from pay_7331.transport.amount_formatter import AmountFormatter
from pay_7331.transport.models import APIRequest


class InvoiceRequests:
    """The requests ``Invoices`` and ``AsyncInvoices`` send."""

    def create(
        self,
        *,
        price: PriceInput,
        order_id: str | None,
        accepted_assets: AcceptedAssets | None,
        destination_address: str | None,
        allow_contract_destination: bool,
        note: str | None,
        metadata: Mapping[str, JsonValue] | None,
        lifetime_seconds: int | None,
        underpayment_tolerance_percent: Amount | None,
        underpaid_open_until: datetime | None,
        return_url: str | None,
        success_url: str | None,
        callback_url: str | None,
        replace_expired: bool,
    ) -> APIRequest:
        return APIRequest(
            method="POST",
            path=("invoices",),
            body=CreateInvoiceBody(
                price=PriceBodyBuilder().build_price_body(price),
                order_id=order_id,
                accepted_assets=accepted_assets,
                destination_address=destination_address,
                allow_contract_destination=allow_contract_destination,
                note=note,
                metadata=metadata,
                lifetime_seconds=lifetime_seconds,
                underpayment_tolerance_percent=AmountFormatter().format_amount(underpayment_tolerance_percent)
                if underpayment_tolerance_percent is not None
                else None,
                underpaid_open_until=underpaid_open_until,
                return_url=return_url,
                success_url=success_url,
                callback_url=callback_url,
                replace_expired=replace_expired,
            ),
        )

    def get(self, invoice_id: str) -> APIRequest:
        return APIRequest(method="GET", path=("invoices", invoice_id))

    def list(
        self,
        *,
        status: InvoiceStatus | str | None,
        order_id_prefix: str | None,
        paid_from: datetime | None,
        limit: int | None,
        cursor: str | None,
    ) -> APIRequest:
        return APIRequest(
            method="GET",
            path=("invoices",),
            query=InvoiceListQuery(
                status=status, order_id_prefix=order_id_prefix, paid_from=paid_from, limit=limit, cursor=cursor
            ),
        )

    def find_by_order_id(self, order_id: str) -> APIRequest:
        return APIRequest(method="GET", path=("invoices",), query=InvoiceByOrderIDQuery(order_id=order_id))

    def cancel(self, invoice_id: str) -> APIRequest:
        return APIRequest(method="POST", path=("invoices", invoice_id, "cancel"))

    def accept_partial_payment(self, invoice_id: str) -> APIRequest:
        return APIRequest(method="POST", path=("invoices", invoice_id, "accept-partial-payment"))

    def export_csv(
        self,
        *,
        status: InvoiceStatus | str | None,
        created_from: datetime | None,
        created_before: datetime | None,
    ) -> APIRequest:
        return APIRequest(
            method="GET",
            path=("invoices", "export.csv"),
            query=InvoiceExportQuery(status=status, created_from=created_from, created_before=created_before),
        )
