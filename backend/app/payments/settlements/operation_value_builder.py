from app.payments.settlements.enums import OperationKind, OperationStatus
from app.payments.settlements.models import KeyOperationValue, OperationValue, StaticDepositSweepOutcome
from app.payments.settlements.tables import OutgoingOperation


class OperationValueBuilder:
    """Builds an operation row's read types: an invoice operation's, a key operation's and a static deposit sweep's
    outcome."""

    def build_operation_value(self, operation: OutgoingOperation) -> OperationValue:
        """An invoice operation's read type; the key operations (no invoice) never become one."""
        if operation.invoice_id is None:
            raise ValueError(f"{operation.kind.value} {operation.id} belongs to no invoice")
        return OperationValue(
            operation_id=operation.id,
            invoice_id=operation.invoice_id,
            kind=operation.kind,
            status=operation.status,
            transaction_hash=operation.transaction_hash,
            recipient_address=operation.recipient_address,
            asset_symbol=operation.asset_symbol,
            amount_base_units=operation.amount_base_units,
            moved_base_units=operation.moved_base_units,
            failure_reason=operation.failure_reason,
            created_at=operation.created_at,
            skipped_token_addresses=tuple(operation.skipped_token_addresses),
        )

    def build_key_operation_value(self, operation: OutgoingOperation) -> KeyOperationValue:
        return KeyOperationValue(
            operation_id=operation.id,
            kind=operation.kind,
            status=operation.status,
            operator_address=operation.operator_address,
            recipient_address=operation.recipient_address,
            asset_symbol=operation.asset_symbol,
            failure_reason=operation.failure_reason,
            block_number=operation.block_number,
            created_at=operation.created_at,
        )

    def build_static_deposit_sweep_outcome(
        self, operation: OutgoingOperation, *, status: OperationStatus
    ) -> StaticDepositSweepOutcome | None:
        """The outcome of a static deposit sweep that just changed to ``status``; None for any other operation (a sweep
        never waits for float)."""
        if (
            operation.kind != OperationKind.STATIC_DEPOSIT_SWEEP
            or operation.static_deposit_address_id is None
            or status == OperationStatus.WAITING_FOR_FLOAT
        ):
            return None
        return StaticDepositSweepOutcome(
            operation_id=operation.id,
            static_deposit_address_id=operation.static_deposit_address_id,
            status=status,
            transaction_hash=operation.transaction_hash,
            failure_reason=operation.failure_reason,
        )
