from app.payments.settlements.enums import OperationKind, OperationStatus
from app.payments.settlements.models import (
    OPERATOR_KEY_FROZEN_FAILURE_REASON,
    SENDER_FAILURE_REASONS,
    KeyOperationValue,
    OperationValue,
    StaticDepositSweepOutcome,
)


class OperationFactsService:
    """Answers what an outgoing operation's kind, status and failure reason mean."""

    def has_invoice(self, kind: OperationKind) -> bool:
        """Sweeps and refunds belong to an invoice; the key operations have none and no invoice effect."""
        return kind in {OperationKind.SWEEP, OperationKind.REFUND}

    def is_deposit_sweep(self, kind: OperationKind) -> bool:
        """The factory's ``sweepToDestination``, for an invoice's deposit or a static deposit address."""
        return kind in {OperationKind.SWEEP, OperationKind.STATIC_DEPOSIT_SWEEP}

    def is_key_operation(self, kind: OperationKind) -> bool:
        """The operator keys' own operations: no invoice, no static deposit address, no effect elsewhere."""
        return kind in {OperationKind.TOP_UP, OperationKind.TREASURY_RETURN, OperationKind.TREASURY_SAFE_CREATION}

    def is_active(self, status: OperationStatus) -> bool:
        """Not yet resolved: it may still move money."""
        match status:
            case (
                OperationStatus.PENDING
                | OperationStatus.WAITING_FOR_FLOAT
                | OperationStatus.BROADCAST
                | OperationStatus.MINED
            ):
                return True
            case OperationStatus.FINAL | OperationStatus.FAILED | OperationStatus.NEEDS_OWNER:
                return False

    def is_sweep_for_another_key(self, operation: OperationValue) -> bool:
        """A failed sweep that only its frozen key ended: the deposit is swept again by another key, not blocked."""
        return (
            operation.kind == OperationKind.SWEEP
            and operation.status == OperationStatus.FAILED
            and operation.failure_reason == OPERATOR_KEY_FROZEN_FAILURE_REASON
        )

    def is_static_deposit_sweep_for_another_key(self, outcome: StaticDepositSweepOutcome) -> bool:
        """Ended only because its key froze: the address is swept again by another key, not blocked."""
        return outcome.status == OperationStatus.FAILED and outcome.failure_reason == OPERATOR_KEY_FROZEN_FAILURE_REASON

    def is_sender_failure(self, operation: KeyOperationValue) -> bool:
        return operation.failure_reason in SENDER_FAILURE_REASONS
