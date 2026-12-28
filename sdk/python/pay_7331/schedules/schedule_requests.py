from collections.abc import Mapping
from datetime import datetime

from pydantic import JsonValue

from pay_7331.enums import ScheduleInterval
from pay_7331.invoices.price_body_builder import PriceBodyBuilder
from pay_7331.models import AcceptedAssets, Amount, PriceInput
from pay_7331.schedules.models import CreateScheduleBody
from pay_7331.transport.amount_formatter import AmountFormatter
from pay_7331.transport.models import APIRequest, PageQuery


class ScheduleRequests:
    """The requests ``Schedules`` and ``AsyncSchedules`` send."""

    def create(
        self,
        *,
        price: PriceInput,
        interval: ScheduleInterval | str,
        starts_at: datetime | None,
        ends_after_invoice_count: int | None,
        ends_at: datetime | None,
        order_id_prefix: str | None,
        accepted_assets: AcceptedAssets | None,
        destination_address: str | None,
        allow_contract_destination: bool,
        note: str | None,
        metadata: Mapping[str, JsonValue] | None,
        lifetime_seconds: int | None,
        underpayment_tolerance_percent: Amount | None,
        return_url: str | None,
        success_url: str | None,
        callback_url: str | None,
    ) -> APIRequest:
        return APIRequest(
            method="POST",
            path=("schedules",),
            body=CreateScheduleBody(
                price=PriceBodyBuilder().build_price_body(price),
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
                underpayment_tolerance_percent=AmountFormatter().format_amount(underpayment_tolerance_percent)
                if underpayment_tolerance_percent is not None
                else None,
                return_url=return_url,
                success_url=success_url,
                callback_url=callback_url,
            ),
        )

    def get(self, schedule_id: str) -> APIRequest:
        return APIRequest(method="GET", path=("schedules", schedule_id))

    def list(self, *, limit: int | None, cursor: str | None) -> APIRequest:
        return APIRequest(method="GET", path=("schedules",), query=PageQuery(limit=limit, cursor=cursor))

    def list_invoices(self, schedule_id: str, *, limit: int | None, cursor: str | None) -> APIRequest:
        return APIRequest(
            method="GET", path=("schedules", schedule_id, "invoices"), query=PageQuery(limit=limit, cursor=cursor)
        )

    def pause(self, schedule_id: str) -> APIRequest:
        return APIRequest(method="POST", path=("schedules", schedule_id, "pause"))

    def resume(self, schedule_id: str) -> APIRequest:
        return APIRequest(method="POST", path=("schedules", schedule_id, "resume"))

    def cancel(self, schedule_id: str) -> APIRequest:
        return APIRequest(method="POST", path=("schedules", schedule_id, "cancel"))
