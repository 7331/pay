from datetime import UTC, datetime
from decimal import Decimal
from http import HTTPStatus

from fastapi import HTTPException

from app.payments.chains.models import AssetConfiguration
from app.payments.invoice_schedules.models import CreateScheduleRequest
from app.payments.invoices.enums import InvoiceErrorCode
from app.payments.invoices.invoice_amount_rules import InvoiceAmountRules
from app.payments.invoices.invoice_creation import MINIMUM_FIAT_INVOICE_AMOUNT
from app.payments.invoices.offered_chains import FIAT_CURRENCIES
from app.shared.base_unit_converter import BaseUnitConverter
from app.shared.enums import RequestErrorCode


class InvoiceScheduleRequestChecker:
    """Checks a new schedule's amount and works out when it starts and ends."""

    def convert_to_utc(self, moment: datetime) -> datetime:
        """A time without a zone is UTC, as the CSV export reads one."""
        return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)

    def raise_if_schedule_amount_is_invalid(
        self, amount: Decimal, *, currency: str, offered: dict[str, list[AssetConfiguration]]
    ) -> None:
        """A fiat amount has at most 2 decimals and is at least the smallest invoice; a crypto amount names exactly one
        chain and that one asset, and is at least its minimum sweep."""
        if currency in FIAT_CURRENCIES:
            if amount != amount.quantize(Decimal("0.01")):
                raise HTTPException(
                    status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.AMOUNT_HAS_TOO_MANY_DECIMALS
                )
            if amount < MINIMUM_FIAT_INVOICE_AMOUNT:
                raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.AMOUNT_BELOW_MINIMUM)
        else:
            only_chain_assets = next(iter(offered.values()))
            if (
                len(offered) != 1
                or len(only_chain_assets) != 1
                or only_chain_assets[0].symbol.casefold() != currency.casefold()
            ):
                raise HTTPException(
                    status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.CRYPTO_PRICE_NEEDS_ONE_ASSET
                )
            asset = only_chain_assets[0]
            InvoiceAmountRules().raise_if_below_minimum_sweep(
                BaseUnitConverter().to_base_units(amount, decimals=asset.decimals),
                asset=asset,
            )

    def resolve_schedule_window(self, schedule_request: CreateScheduleRequest) -> tuple[datetime, datetime | None]:
        """When the schedule starts (now when not given) and ends; ends_at is refused next to ends_after_invoice_count
        or at or before starts_at."""
        starts_at = self.convert_to_utc(schedule_request.starts_at) if schedule_request.starts_at else datetime.now(UTC)
        ends_at = self.convert_to_utc(schedule_request.ends_at) if schedule_request.ends_at else None
        if ends_at is not None and schedule_request.ends_after_invoice_count is not None:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.CONFLICTING_FIELDS)
        if ends_at is not None and ends_at <= starts_at:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.TIME_RANGE_INVALID)
        return starts_at, ends_at
