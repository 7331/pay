from decimal import Decimal

from app.payments.chains.asset_facts_service import AssetFactsService
from app.payments.chains.models import AssetConfiguration
from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.enums import ApiErrorCode

# The smallest fiat invoice is 1 USD; a EUR one is at least 1 EUR.
MINIMUM_FIAT_INVOICE_AMOUNT = Decimal("1.00")


class InvoiceAmountRules:
    """Refuses an amount too small to invoice, or a fiat one with more decimals than its currency has."""

    def refuse_below_minimum_sweep(self, amount_due_base_units: int, *, asset: AssetConfiguration) -> None:
        """An invoice for less than the asset's minimum sweep amount would cost more gas to sweep than it brings."""
        if amount_due_base_units < AssetFactsService().get_minimum_sweep_base_units(asset):
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR,
                message=f"price.amount: below the minimum of {format(asset.minimum_sweep_amount, 'f')} {asset.symbol} for this asset",
            )

    def refuse_invalid_fiat_amount(self, amount: Decimal, *, currency: str) -> None:
        """A fiat amount has at most 2 decimals and is at least ``MINIMUM_FIAT_INVOICE_AMOUNT``."""
        if amount != amount.quantize(Decimal("0.01")):
            # It was rounded silently before (1.005 USD became 1.00, 2026-10-09).
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR, message="price.amount: at most 2 decimals for a fiat currency"
            )
        if amount < MINIMUM_FIAT_INVOICE_AMOUNT:
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR,
                message=f"price.amount: the smallest invoice is {MINIMUM_FIAT_INVOICE_AMOUNT} {currency}",
            )
