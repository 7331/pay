from decimal import Decimal
from http import HTTPStatus

from fastapi import HTTPException

from app.payments.chains.asset_facts_service import AssetFactsService
from app.payments.chains.models import AssetConfiguration
from app.payments.invoices.enums import InvoiceErrorCode
from app.shared.enums import RequestErrorCode

# The smallest fiat invoice is 1 USD; a EUR one is at least 1 EUR.
MINIMUM_FIAT_INVOICE_AMOUNT = Decimal("1.00")


class InvoiceAmountRules:
    """Refuses an amount too small to invoice, or a fiat one with more decimals than its currency has."""

    def raise_if_below_minimum_sweep(self, amount_due_base_units: int, *, asset: AssetConfiguration) -> None:
        """An invoice for less than the asset's minimum sweep amount would cost more gas to sweep than it brings."""
        if amount_due_base_units < AssetFactsService().get_minimum_sweep_base_units(asset):
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.AMOUNT_BELOW_ASSET_MINIMUM)

    def raise_if_fiat_amount_is_invalid(self, amount: Decimal) -> None:
        """A fiat amount has at most 2 decimals and is at least ``MINIMUM_FIAT_INVOICE_AMOUNT``."""
        if amount != amount.quantize(Decimal("0.01")):
            # It was rounded silently before (1.005 USD became 1.00, 2026-10-09).
            raise HTTPException(
                status_code=HTTPStatus.BAD_REQUEST, detail=RequestErrorCode.AMOUNT_HAS_TOO_MANY_DECIMALS
            )
        if amount < MINIMUM_FIAT_INVOICE_AMOUNT:
            raise HTTPException(status_code=HTTPStatus.BAD_REQUEST, detail=InvoiceErrorCode.AMOUNT_BELOW_MINIMUM)
