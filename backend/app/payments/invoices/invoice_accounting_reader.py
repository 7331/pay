from decimal import Decimal

from app.payments.chains.models import AssetConfiguration
from app.payments.invoices.accounting_service import AccountingState, InvoiceTerms
from app.payments.invoices.tables import Invoice


class InvoiceAccountingReader:
    """Reads off an invoice's row what the money rules (``accounting_service.py``) work on: where its accounting
    stands and what it asks."""

    def read_accounting_state(self, invoice: Invoice) -> AccountingState:
        return AccountingState(
            status=invoice.status,
            received_base_units=invoice.received_base_units,
            credited_fiat_amount=invoice.credited_fiat_amount,
            excess_base_units=invoice.excess_base_units,
        )

    def read_terms(self, invoice: Invoice, *, asset: AssetConfiguration, minimum_refund_usd: Decimal) -> InvoiceTerms:
        return InvoiceTerms(
            fiat_amount=invoice.fiat_amount,
            crypto_amount_base_units=invoice.crypto_amount_base_units,
            accuracy_percent=invoice.accuracy_percent,
            decimals=asset.decimals,
            quote_decimals=asset.quote_decimals,
            minimum_refund_usd=minimum_refund_usd,
        )
