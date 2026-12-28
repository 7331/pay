from datetime import datetime, timezone

from pay_7331.enums import InvoiceStatus
from pay_7331.models import Invoice


class InvoiceChecker:
    """Tells what an invoice allows, whether you read it from the API or got it in a webhook. It sends nothing."""

    def is_paid(self, invoice: Invoice) -> bool:
        """The money is final and the order can be fulfilled: ``paid`` or ``overpaid``, a partial payment you
        accepted included."""
        return invoice.status in {InvoiceStatus.PAID, InvoiceStatus.OVERPAID}

    def is_payable(self, invoice: Invoice) -> bool:
        """The customer can still pay at ``url``: nothing was paid and the payment window is open, or it is underpaid
        and still takes top-ups. False while a payment is already on its way, so that nobody is asked to pay twice."""
        if invoice.is_payment_seen or invoice.closed_at is not None:
            return False
        now = datetime.now(timezone.utc)
        match invoice.status:
            case InvoiceStatus.AWAITING_ASSET | InvoiceStatus.AWAITING_PAYMENT:
                return invoice.expires_at is None or now < invoice.expires_at
            case InvoiceStatus.UNDERPAID:
                return invoice.underpaid_open_until is None or now < invoice.underpaid_open_until
            case _:
                return False

    def is_cancellable(self, invoice: Invoice) -> bool:
        """``pay.invoices.cancel`` would take it: ``awaiting_asset`` or ``awaiting_payment`` with no money received or
        on its way."""
        return (
            invoice.status in {InvoiceStatus.AWAITING_ASSET, InvoiceStatus.AWAITING_PAYMENT}
            and not invoice.amount_received
            and not invoice.is_payment_seen
        )
