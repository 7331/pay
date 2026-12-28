from app.payments.chains.models import AssetConfiguration, MoneroChainConfiguration
from app.payments.invoices.invoice_snapshot import InvoiceSnapshot
from app.payments.invoices.models import InvoiceMoneroDetails, InvoicePublicPayment
from app.payments.invoices.monero_payment_rules import MoneroPaymentRules
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class MoneroInvoicePresenter:
    """Shows what only a Monero invoice has (PLAN.md section 14): its confirmations and its credited outputs."""

    def __init__(self) -> None:
        self.decimal_amount_formatter = DecimalAmountFormatter()

    def find_confirmations(self, snapshot: InvoiceSnapshot) -> tuple[int, int] | None:
        """(confirmations, confirmations_final) of a Monero invoice's best payment: its newest credited one, the one the
        invoice waits on (every older one is at least as deep), at the confirmed tip the watcher last stored
        (``latest_reading_block_number``, the tip final counting reads). None on an EVM invoice and while nothing is
        credited."""
        match snapshot.chain:
            case MoneroChainConfiguration() as chain:
                credited_heights = [
                    monero_payment.block_height
                    for monero_payment in snapshot.monero_payments
                    if MoneroPaymentRules().is_credited(monero_payment) and monero_payment.block_height is not None
                ]
                if not credited_heights:
                    return None
                newest_credited = next(
                    monero_payment
                    for monero_payment in snapshot.monero_payments
                    if MoneroPaymentRules().is_credited(monero_payment)
                    and monero_payment.block_height == max(credited_heights)
                )
                confirmations = MoneroPaymentRules().count_confirmations(
                    newest_credited, tip_height=snapshot.invoice.latest_reading_block_number
                )
                return confirmations, MoneroPaymentRules().get_invoice_confirmations_final(
                    snapshot.invoice, chain=chain
                )
            case _:
                return None

    def present_monero_details(self, snapshot: InvoiceSnapshot) -> InvoiceMoneroDetails | None:
        """The account's Monero block: None on an EVM invoice; on a Monero one the confirmations are 0 while nothing is
        credited."""
        invoice = snapshot.invoice
        if invoice.subaddress_minor is None:
            return None
        match snapshot.chain:
            case MoneroChainConfiguration() as chain:
                confirmations = self.find_confirmations(snapshot)
                return InvoiceMoneroDetails(
                    confirmations=confirmations[0] if confirmations is not None else 0,
                    confirmations_final=MoneroPaymentRules().get_invoice_confirmations_final(invoice, chain=chain),
                )
            case _:
                return None

    def present_monero_payments(
        self, snapshot: InvoiceSnapshot, *, asset: AssetConfiguration
    ) -> list[InvoicePublicPayment]:
        """A Monero invoice's credited outputs as payments: the txid, no sender (ring signatures hide it), the height, and
        ``final`` once counted at final. Pool and held outputs are not payments yet."""
        match snapshot.chain:
            case MoneroChainConfiguration() as chain:
                return [
                    InvoicePublicPayment(
                        transaction_hash=monero_payment.txid,
                        sender=None,
                        amount=self.decimal_amount_formatter.format_base_units(
                            monero_payment.amount_piconero, decimals=asset.decimals
                        ),
                        block_number=monero_payment.block_height,
                        final=MoneroPaymentRules().is_counted_at_final(
                            monero_payment,
                            tip_height=snapshot.invoice.latest_reading_block_number,
                            confirmations_final=MoneroPaymentRules().get_invoice_confirmations_final(
                                snapshot.invoice, chain=chain
                            ),
                        ),
                    )
                    for monero_payment in snapshot.monero_payments
                    if MoneroPaymentRules().is_credited(monero_payment) and monero_payment.block_height is not None
                ]
            case _:
                return []
