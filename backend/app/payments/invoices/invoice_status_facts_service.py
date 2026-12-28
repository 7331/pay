from app.payments.invoices.enums import InvoiceStatus


class InvoiceStatusFactsService:
    """Answers what an invoice's status implies."""

    def is_settled_by_payment(self, status: InvoiceStatus) -> bool:
        """Paid in full or over: the deposit is swept."""
        match status:
            case InvoiceStatus.PAID | InvoiceStatus.OVERPAID:
                return True
            case (
                InvoiceStatus.AWAITING_ASSET
                | InvoiceStatus.AWAITING_PAYMENT
                | InvoiceStatus.CONFIRMING
                | InvoiceStatus.UNDERPAID
                | InvoiceStatus.EXPIRED
                | InvoiceStatus.CANCELLED
            ):
                return False
