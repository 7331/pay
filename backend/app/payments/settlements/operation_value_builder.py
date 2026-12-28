from app.payments.settlements.models import OperationValue, StaticDepositSweep
from app.payments.settlements.tables import OutgoingOperation


class OperationValueBuilder:
    """Builds an operation row's read types: an invoice operation's and a static deposit sweep's."""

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

    def build_static_deposit_sweep(self, operation: OutgoingOperation) -> StaticDepositSweep:
        if operation.static_deposit_address_id is None:
            raise ValueError(f"{operation.kind.value} {operation.id} belongs to no static deposit address")
        return StaticDepositSweep(
            operation_id=operation.id,
            static_deposit_address_id=operation.static_deposit_address_id,
            status=operation.status,
            transaction_hash=operation.transaction_hash,
            failure_reason=operation.failure_reason,
            created_at=operation.created_at,
        )
