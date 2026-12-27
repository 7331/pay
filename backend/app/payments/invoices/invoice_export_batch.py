from app.payments.invoices.tables import (
    DepositSweepEvent,
    Invoice,
    InvoicePayment,
    InvoiceStrayPayment,
    MoneroPayment,
)
from app.payments.price_quotes.models import QuoteValue
from app.payments.settlements.models import OperationValue


class InvoiceExportBatch:
    """One batch of invoices and everything their rows are built from, read on one session."""

    def __init__(
        self,
        *,
        invoices: list[Invoice],
        payments: list[InvoicePayment],
        stray_payments: list[InvoiceStrayPayment],
        monero_payments: list[MoneroPayment],
        sweep_events: list[DepositSweepEvent],
        operations: list[OperationValue],
        quotes_by_invoice: dict[str, list[QuoteValue]],
    ) -> None:
        self.invoices = invoices
        self.payments_by_invoice = self.group_by_invoice(payments)
        self.stray_payments_by_invoice = self.group_by_invoice(stray_payments)
        self.monero_payments_by_invoice = self.group_by_invoice(monero_payments)
        self.operations_by_invoice: dict[str, list[OperationValue]] = {}
        for operation in operations:
            self.operations_by_invoice.setdefault(operation.invoice_id, []).append(operation)
        self.sweep_events_by_deposit: dict[tuple[str, str], list[DepositSweepEvent]] = {}
        for event in sweep_events:
            self.sweep_events_by_deposit.setdefault((event.chain_key, event.deposit_address), []).append(event)
        self.quotes_by_invoice = quotes_by_invoice

    def group_by_invoice[RowWithInvoice: InvoicePayment | InvoiceStrayPayment | MoneroPayment](
        self,
        rows: list[RowWithInvoice],
    ) -> dict[str, list[RowWithInvoice]]:
        grouped: dict[str, list[RowWithInvoice]] = {}
        for row in rows:
            grouped.setdefault(row.invoice_id, []).append(row)
        return grouped
