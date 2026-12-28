from decimal import Decimal

from app.payments.invoices.accounting_service import InvoiceAccountingService
from app.payments.invoices.invoice_accounting_reader import InvoiceAccountingReader
from app.payments.invoices.invoice_snapshot import InvoiceSnapshot
from app.payments.invoices.invoice_status_facts_service import InvoiceStatusFactsService
from app.payments.price_quotes.quote_facts_service import QuoteFactsService


class InvoiceAmountDueCalculator:
    """Works out what an invoice asks and what is left of it, as its pages show them."""

    def __init__(self) -> None:
        self.invoice_accounting_reader = InvoiceAccountingReader()
        self.invoice_status_facts_service = InvoiceStatusFactsService()
        self.quote_facts_service = QuoteFactsService()

    def find_price_in_fiat(self, snapshot: InvoiceSnapshot) -> Decimal | None:
        """Fiat units per asset unit for the remainder: the live quote's, else the last quote's (a lapsed quote still
        shows what was asked; the payer asks for a fresh one)."""
        if snapshot.latest_quote is not None:
            return self.quote_facts_service.get_asset_price_in_fiat(snapshot.latest_quote)
        return None

    def compute_amount_due_and_remaining(self, snapshot: InvoiceSnapshot) -> tuple[int | None, int | None]:
        """(amount due, remaining) in base units; both None until a coin is picked."""
        invoice = snapshot.invoice
        asset = snapshot.asset
        if asset is None:
            return None, None
        remaining = InvoiceAccountingService().compute_remaining_base_units(
            self.invoice_accounting_reader.read_accounting_state(invoice),
            terms=self.invoice_accounting_reader.read_terms(
                invoice, asset=asset, minimum_refund_usd=snapshot.minimum_refund_usd
            ),
            asset_price_in_fiat=self.find_price_in_fiat(snapshot),
        )
        if self.invoice_status_facts_service.is_settled_by_payment(invoice.status):
            return invoice.amount_due_base_units, remaining
        if remaining is not None:
            return invoice.received_base_units + remaining, remaining
        return None, remaining
