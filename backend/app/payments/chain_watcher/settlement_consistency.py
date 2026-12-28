from app.payments.chain_watcher.models import ReconciliationFinding
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import EVMChainConfiguration
from app.payments.invoices.enums import InvoiceStatus
from app.payments.invoices.models import InvoiceSettlementState
from app.payments.settlements.enums import OperationKind, OperationStatus
from app.payments.settlements.models import OperationValue
from app.payments.settlements.operation_facts_service import OperationFactsService
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class SettlementConsistencyFinder:
    """The settlement consistency findings of ``ReconciliationService``: an invoice whose operations say its sweep or
    refund had an outcome the invoice does not show."""

    def find_unapplied_failed_sweep_finding(
        self,
        invoice_id: str,
        *,
        state: InvoiceSettlementState | None,
        operations: list[OperationValue],
        sweep_transactions_by_deposit: dict[str, set[str]],
    ) -> ReconciliationFinding | None:
        """A failed sweep on an invoice that is not ``sweep_blocked`` and has had no later sweep and no ``DepositSwept``
        since: the failure looks unapplied. None for a blocked or a since swept one."""
        if state is None or state.sweep_blocked:
            return None  # A blocked sweep is the outgoing operations check's.
        last_failed_sweep = self.get_last_failed_sweep(operations)
        if self.is_swept_after(
            last_failed_sweep,
            operations=operations,
            sweep_transactions=sweep_transactions_by_deposit.get(state.deposit_address, set()),
        ):
            return None
        return ReconciliationFinding(
            problem_key=f"sweep_failed_unblocked:{invoice_id}",
            alert_kind=None,
            invoice_id=invoice_id,
            message=f"Sweep {last_failed_sweep.operation_id} of {invoice_id} failed, but the invoice is not "
            "sweep_blocked and nothing swept its deposit since: the failure looks unapplied; check the "
            f"deposit, then `sweep-invoice {invoice_id}`.",
            columns={
                "invoice": invoice_id,
                "problem": "failed sweep, not blocked",
                "detail": f"sweep {last_failed_sweep.operation_id} failed",
            },
        )

    def get_last_failed_sweep(self, operations: list[OperationValue]) -> OperationValue:
        return max(
            (
                operation
                for operation in operations
                if operation.kind == OperationKind.SWEEP
                and operation.status == OperationStatus.FAILED
                and not OperationFactsService().is_sweep_for_another_key(operation)
            ),
            key=lambda operation: operation.operation_id,
        )

    def is_swept_after(
        self, failed_sweep: OperationValue, *, operations: list[OperationValue], sweep_transactions: set[str]
    ) -> bool:
        """Whether a later sweep was made, or a ``DepositSwept`` came from a transaction that is not an earlier sweep's:
        someone swept after the failure."""
        sweeps = [operation for operation in operations if operation.kind == OperationKind.SWEEP]
        if any(sweep.operation_id > failed_sweep.operation_id for sweep in sweeps):
            return True
        return bool(sweep_transactions - {sweep.transaction_hash for sweep in sweeps})

    def find_underpaid_refunded_in_full_finding(
        self,
        invoice_id: str,
        *,
        chain: EVMChainConfiguration,
        state: InvoiceSettlementState | None,
        operations: list[OperationValue],
    ) -> ReconciliationFinding | None:
        """An underpaid invoice whose final refunds in its own asset moved at least what it received: the refund's
        cancel looks missed. None otherwise."""
        if state is None or state.status != InvoiceStatus.UNDERPAID.value or state.received_base_units <= 0:
            return None
        refunded_base_units = sum(
            operation.moved_base_units if operation.moved_base_units is not None else operation.amount_base_units or 0
            for operation in operations
            if operation.kind == OperationKind.REFUND
            and operation.status == OperationStatus.FINAL
            and operation.asset_symbol == state.asset_symbol
        )
        if refunded_base_units < state.received_base_units:
            return None
        asset = ChainFactsService().find_asset(chain, symbol=state.asset_symbol or "")
        decimals = asset.decimals if asset else 0
        return ReconciliationFinding(
            problem_key=f"underpaid_refunded:{invoice_id}",
            alert_kind=None,
            invoice_id=invoice_id,
            message=f"{invoice_id} is still underpaid, but its final refunds moved "
            f"{DecimalAmountFormatter().format_base_units(refunded_base_units, decimals=decimals)} of the "
            f"{DecimalAmountFormatter().format_base_units(state.received_base_units, decimals=decimals)} {state.asset_symbol} it "
            "received: the refund's cancel looks missed.",
            columns={
                "invoice": invoice_id,
                "problem": "underpaid, refunded in full",
                "detail": f"{DecimalAmountFormatter().format_base_units(refunded_base_units, decimals=decimals)} of "
                f"{DecimalAmountFormatter().format_base_units(state.received_base_units, decimals=decimals)} {state.asset_symbol}",
            },
        )
