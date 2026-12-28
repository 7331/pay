from datetime import datetime
from decimal import Decimal

from app.payments.chains.models import AssetConfiguration
from app.payments.invoices.accounting_service import InvoiceAccountingService
from app.payments.invoices.enums import InvoiceStatus
from app.payments.invoices.invoice_snapshot import InvoiceSnapshot
from app.payments.invoices.tables import Invoice


class RefundEligibilityService:
    """Answers whether money on an invoice may go back from the operator float: who the invoice pays, whether its
    payment window has passed, and whether an amount is worth the minimum refund."""

    def pays_the_operator(
        self, invoice: Invoice, *, operator_account_ids: tuple[int, ...], operator_destination_address: str
    ) -> bool:
        """Whether the invoice is one of the operator's own accounts' (``PAY_OPERATOR_ACCOUNT_IDS``) and its money goes to
        the operator's own address (``PAY_DEFAULT_DESTINATION_ADDRESS``). Only then may the operator float refund anything
        on it: a float refund on top of a sweep to someone else's address would be free money from the float, and an
        invoice anyone else made to the operator's address would let them spend the float's gas on refund after refund.
        Every refund path checks this."""
        return (
            invoice.account_id is not None
            and invoice.account_id in operator_account_ids
            and bool(operator_destination_address)
            and invoice.destination_address == operator_destination_address
        )

    def is_underpaid_within_payment_window(self, invoice: Invoice, *, now: datetime) -> bool:
        """An underpaid amount can be asked back only after ``expires_at``: a refund closes
        the invoice, so before that anyone could drain the float or close a payer's open invoice."""
        return invoice.status == InvoiceStatus.UNDERPAID and invoice.expires_at is not None and now < invoice.expires_at

    def is_at_least_minimum(self, base_units: int, *, snapshot: InvoiceSnapshot) -> bool:
        return self.is_asset_amount_at_least_minimum(base_units, asset=snapshot.asset, snapshot=snapshot)

    def is_asset_amount_at_least_minimum(
        self, base_units: int, *, asset: AssetConfiguration | None, snapshot: InvoiceSnapshot
    ) -> bool:
        """False without a price too: callers that decide something once check ``has_usd_price`` first, since a
        missing price means "decide later", never "below the minimum" (2026-10-12)."""
        price_usd = self.find_usd_price(asset, snapshot=snapshot)
        if asset is None or price_usd is None:
            return False
        return (
            InvoiceAccountingService().convert_to_whole_units(base_units, decimals=asset.decimals) * price_usd
            >= snapshot.minimum_refund_usd
        )

    def find_usd_price(self, asset: AssetConfiguration | None, *, snapshot: InvoiceSnapshot) -> Decimal | None:
        if asset is None or snapshot.prices is None:
            return None
        return snapshot.prices.asset_prices_usd.get(asset.symbol)

    def has_usd_price(self, asset: AssetConfiguration | None, *, snapshot: InvoiceSnapshot) -> bool:
        return self.find_usd_price(asset, snapshot=snapshot) is not None
