from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import AssetConfiguration
from app.payments.invoices.accounting_service import InvoiceAccountingService, RefundableSplit, SenderRefundable
from app.payments.invoices.enums import InvoiceStatus
from app.payments.invoices.invoice_snapshot import InvoiceSnapshot
from app.payments.settlements.enums import OperationKind, OperationStatus
from app.payments.settlements.models import OperationValue


class RefundableAmountsService:
    """Works out what each sender may get back on an invoice, in its own asset and in every stray one, less the refunds
    that moved or may still move."""

    def __init__(self) -> None:
        self.chain_facts_service = ChainFactsService()

    def list_refunds_in_asset(
        self, operations: list[OperationValue], *, asset_symbol: str | None
    ) -> list[OperationValue]:
        """Refunds in one asset. The invoice's own refunds are those in its asset; a stray payment sent back is in
        another one, and its base units must never mix into the invoice's (INC-001, 2026-10-11)."""
        return [
            operation
            for operation in operations
            if operation.kind == OperationKind.REFUND and operation.asset_symbol == asset_symbol
        ]

    def sum_refunds_by_sender(self, operations: list[OperationValue], *, asset_symbol: str | None) -> dict[str, int]:
        """Refunds in the asset that moved or may still move money, per recipient."""
        totals: dict[str, int] = {}
        for operation in self.list_refunds_in_asset(operations, asset_symbol=asset_symbol):
            # Only a proven failure (a reverted receipt) frees the amount; needs_owner keeps it reserved.
            if operation.status == OperationStatus.FAILED:
                continue
            if operation.recipient_address is None:
                continue
            totals[operation.recipient_address] = totals.get(operation.recipient_address, 0) + (
                operation.amount_base_units or 0
            )
        return totals

    def compute_refundable_split(self, snapshot: InvoiceSnapshot) -> RefundableSplit:
        invoice = snapshot.invoice
        match invoice.status:
            case InvoiceStatus.OVERPAID:
                filled = invoice.received_base_units - invoice.excess_base_units
            case InvoiceStatus.UNDERPAID:
                filled = 0
            case (
                InvoiceStatus.AWAITING_ASSET
                | InvoiceStatus.AWAITING_PAYMENT
                | InvoiceStatus.CONFIRMING
                | InvoiceStatus.PAID
                | InvoiceStatus.EXPIRED
                | InvoiceStatus.CANCELLED
            ):
                filled = invoice.received_base_units
        return InvoiceAccountingService().split_refundable(
            [payment for payment in snapshot.payments if payment.final],
            received_base_units=invoice.received_base_units,
            filled_base_units=filled,
            refunded_by_sender=self.sum_refunds_by_sender(snapshot.operations, asset_symbol=invoice.asset_symbol),
        )

    def compute_stray_refundables(self, snapshot: InvoiceSnapshot) -> list[tuple[AssetConfiguration, SenderRefundable]]:
        """Per known sender and coin, final stray rows only; money no transaction explains has no sender to send it back
        to."""
        if snapshot.chain is None:
            return []
        final_by_sender_and_symbol: dict[tuple[str, str], int] = {}
        senders_with_code: set[str] = set()
        for stray_payment in snapshot.stray_payments:
            if not stray_payment.final or stray_payment.sender is None:
                continue
            key = (stray_payment.sender, stray_payment.asset_symbol)
            final_by_sender_and_symbol[key] = final_by_sender_and_symbol.get(key, 0) + stray_payment.amount_base_units
            if stray_payment.sender_has_code:
                senders_with_code.add(stray_payment.sender)
        refundables: list[tuple[AssetConfiguration, SenderRefundable]] = []
        for (sender, asset_symbol), amount in final_by_sender_and_symbol.items():
            if (asset := self.chain_facts_service.find_asset(snapshot.chain, symbol=asset_symbol)) is None:
                continue
            refunded = self.sum_refunds_by_sender(snapshot.operations, asset_symbol=asset_symbol).get(sender, 0)
            refundable = SenderRefundable(
                sender=sender,
                sender_has_code=sender in senders_with_code,
                refundable_base_units=max(0, amount - refunded),
            )
            refundables.append((asset, refundable))
        return refundables
