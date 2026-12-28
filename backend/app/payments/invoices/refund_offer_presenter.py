from datetime import UTC, datetime

from app.payments.invoices.accounting_service import RefundableSplit
from app.payments.invoices.enums import InvoiceStatus, RefundUnavailableReason
from app.payments.invoices.invoice_snapshot import InvoiceSnapshot
from app.payments.invoices.models import InvoiceRefundOffer, RefundOfferSender
from app.payments.invoices.refund_eligibility_service import RefundEligibilityService
from app.payments.invoices.refundable_amounts_service import RefundableAmountsService
from app.payments.settlements.enums import OperationStatus
from app.payments.settlements.models import OperationValue
from app.payments.settlements.operation_facts_service import OperationFactsService
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class RefundOfferPresenter:
    """Shows who may ask for a refund on an invoice and how much, or why nobody can."""

    def __init__(self) -> None:
        self.refundable_amounts_service = RefundableAmountsService()
        self.refund_eligibility_service = RefundEligibilityService()
        self.operation_facts_service = OperationFactsService()
        self.decimal_amount_formatter = DecimalAmountFormatter()

    def present_refund_offer(self, snapshot: InvoiceSnapshot) -> InvoiceRefundOffer:
        """Available senders, or the reason none is."""
        asset = snapshot.asset
        if asset is None:
            return self.present_unavailable_offer(RefundUnavailableReason.NOT_OVERPAID)
        refunds = self.refundable_amounts_service.list_refunds_in_asset(
            snapshot.operations, asset_symbol=snapshot.invoice.asset_symbol
        )
        blocking_reason = self.find_blocking_reason(snapshot, refunds=refunds)
        if blocking_reason is not None:
            return self.present_unavailable_offer(blocking_reason)
        split = self.refundable_amounts_service.compute_refundable_split(snapshot)
        positive = [sender for sender in split.senders if sender.refundable_base_units > 0]
        offerable = [sender for sender in positive if not sender.sender_has_code]
        if offerable and not self.refund_eligibility_service.has_usd_price(asset, snapshot=snapshot):
            # Without a price the minimum is unknown, not missed (2026-10-13).
            return self.present_unavailable_offer(RefundUnavailableReason.PRICE_UNAVAILABLE)
        above_minimum = [
            sender
            for sender in offerable
            if self.refund_eligibility_service.is_at_least_minimum(sender.refundable_base_units, snapshot=snapshot)
        ]
        if above_minimum:
            return InvoiceRefundOffer(
                is_available=True,
                unavailable_reason=None,
                senders=[
                    RefundOfferSender(
                        from_address=sender.sender,
                        amount=self.decimal_amount_formatter.format_base_units(
                            sender.refundable_base_units, decimals=asset.decimals
                        ),
                    )
                    for sender in above_minimum
                ],
            )
        return self.present_unavailable_offer(
            self.find_reason_without_sender(
                split, has_offerable_sender=bool(offerable), has_positive_sender=bool(positive), refunds=refunds
            )
        )

    def present_unavailable_offer(self, reason: RefundUnavailableReason) -> InvoiceRefundOffer:
        return InvoiceRefundOffer(is_available=False, unavailable_reason=reason, senders=[])

    def find_blocking_reason(
        self, snapshot: InvoiceSnapshot, *, refunds: list[OperationValue]
    ) -> RefundUnavailableReason | None:
        """Why no refund is offered before any sender is weighed, or None."""
        invoice = snapshot.invoice
        if invoice.status not in {InvoiceStatus.OVERPAID, InvoiceStatus.UNDERPAID}:
            return RefundUnavailableReason.NOT_OVERPAID
        if not snapshot.float_refunds_allowed:
            return RefundUnavailableReason.RECEIVER_SETTLES
        if self.refund_eligibility_service.is_underpaid_within_payment_window(invoice, now=datetime.now(UTC)):
            return RefundUnavailableReason.PAYMENT_WINDOW_OPEN
        if any(self.operation_facts_service.is_active(operation.status) for operation in refunds):
            return RefundUnavailableReason.REFUND_IN_PROGRESS
        if invoice.status == InvoiceStatus.OVERPAID and invoice.automatic_refund_deferred_since is not None:
            # The excess goes back by itself once a price is readable (2026-10-12).
            return RefundUnavailableReason.REFUND_IN_PROGRESS
        return None

    def find_reason_without_sender(
        self,
        split: RefundableSplit,
        *,
        has_offerable_sender: bool,
        has_positive_sender: bool,
        refunds: list[OperationValue],
    ) -> RefundUnavailableReason:
        """Why no sender is offered once every sender is weighed."""
        if has_offerable_sender:
            return RefundUnavailableReason.BELOW_MINIMUM
        if has_positive_sender:
            return RefundUnavailableReason.CONTRACT_SENDER
        if any(operation.status == OperationStatus.FINAL for operation in refunds):
            return RefundUnavailableReason.ALREADY_REFUNDED
        if split.unknown_sender_base_units > 0:
            return RefundUnavailableReason.UNKNOWN_SENDER
        if any(operation.status == OperationStatus.NEEDS_OWNER for operation in refunds):
            # The owner is still to settle it, and its amount stays reserved until then.
            return RefundUnavailableReason.REFUND_IN_PROGRESS
        return RefundUnavailableReason.NOT_OVERPAID
