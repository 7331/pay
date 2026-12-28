from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.invoices.enums import InvoiceSweepStatus
from app.payments.invoices.invoice_snapshot import InvoiceSnapshot
from app.payments.invoices.models import InvoiceRefund, InvoiceSweep
from app.payments.settlements.enums import OperationKind, OperationStatus
from app.payments.settlements.models import OperationValue
from app.payments.settlements.operation_facts_service import OperationFactsService
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class InvoiceMovementsPresenter:
    """Shows the money that left an invoice's deposit or went back to a payer: its sweeps and its refunds."""

    def __init__(self) -> None:
        self.chain_facts_service = ChainFactsService()
        self.operation_facts_service = OperationFactsService()
        self.decimal_amount_formatter = DecimalAmountFormatter()

    def present_sweeps(self, snapshot: InvoiceSnapshot) -> list[InvoiceSweep]:
        """Every final sweep in every asset (a stray coin's too, INC-001), then the gateway's sweeps under way or
        failed."""
        asset_by_token = {asset.token_address: asset for asset in snapshot.chain.assets} if snapshot.chain else {}
        views = [
            InvoiceSweep(
                transaction_hash=event.transaction_hash,
                asset_symbol=asset.symbol,
                amount=self.decimal_amount_formatter.format_base_units(
                    event.amount_base_units, decimals=asset.decimals
                ),
                status=InvoiceSweepStatus.FINAL,
            )
            for event in snapshot.sweep_events
            if (asset := asset_by_token.get(event.token_address)) is not None
        ]
        views.extend(
            InvoiceSweep(
                transaction_hash=operation.transaction_hash,
                asset_symbol=None,
                amount=None,
                status=InvoiceSweepStatus(operation.status.value),
            )
            for operation in snapshot.operations
            if operation.kind == OperationKind.SWEEP and self.operation_facts_service.is_active(operation.status)
        )
        views.extend(
            InvoiceSweep(
                transaction_hash=operation.transaction_hash,
                asset_symbol=None,
                amount=None,
                status=InvoiceSweepStatus.FAILED,
            )
            for operation in snapshot.operations
            # A frozen key's sweep, ended so another key sweeps (2026-10-13), failed nothing the payer or account should
            # see.
            if operation.kind == OperationKind.SWEEP
            and operation.status == OperationStatus.FAILED
            and not self.operation_facts_service.is_sweep_for_another_key(operation)
        )
        return views

    def is_superseded_refund_failure(self, operation: OperationValue, *, later_refunds: list[OperationValue]) -> bool:
        """A failed refund followed by an attempt to the same sender in the same coin that was sent or is under way."""
        return operation.status == OperationStatus.FAILED and any(
            later_refund.status == OperationStatus.FINAL or self.operation_facts_service.is_active(later_refund.status)
            for later_refund in later_refunds
            if (later_refund.recipient_address or "").casefold() == (operation.recipient_address or "").casefold()
            and later_refund.asset_symbol == operation.asset_symbol
        )

    def present_refunds(self, snapshot: InvoiceSnapshot, *, hide_superseded_failures: bool) -> list[InvoiceRefund]:
        """Every refund attempt, oldest first; none on a chain that is switched off or in a coin no longer listed, whose
        decimals are unknown. With ``hide_superseded_failures`` (the payer's view) a failed attempt is left out once a
        later one to the same sender in the same coin replaced it."""
        if snapshot.chain is None:
            return []
        refund_operations = [operation for operation in snapshot.operations if operation.kind == OperationKind.REFUND]
        views: list[InvoiceRefund] = []
        for index, operation in enumerate(refund_operations):
            if hide_superseded_failures and self.is_superseded_refund_failure(
                operation, later_refunds=refund_operations[index + 1 :]
            ):
                continue
            asset = self.chain_facts_service.find_asset(snapshot.chain, symbol=operation.asset_symbol or "")
            if asset is None:
                # A coin no longer in chains.toml: without its decimals any amount shown would be wrong.
                continue
            views.append(
                InvoiceRefund(
                    transaction_hash=operation.transaction_hash,
                    to_address=operation.recipient_address,
                    asset_symbol=asset.symbol,
                    amount=self.decimal_amount_formatter.format_base_units(
                        operation.amount_base_units or 0, decimals=asset.decimals
                    ),
                    status=operation.status,
                )
            )
        return views
