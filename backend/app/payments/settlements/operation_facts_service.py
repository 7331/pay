from app.payments.settlements.enums import OperationFailureReason, OperationKind, OperationStatus
from app.payments.settlements.models import (
    OperationValue,
    StaticDepositSweepOutcome,
)


class OperationFactsService:
    """Answers what an outgoing operation's kind, status and failure reason mean."""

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
            and operation.failure_reason == OperationFailureReason.OPERATOR_KEY_FROZEN
        )

    def is_static_deposit_sweep_for_another_key(self, outcome: StaticDepositSweepOutcome) -> bool:
        """Ended only because its key froze: the address is swept again by another key, not blocked."""
        return (
            outcome.status == OperationStatus.FAILED
            and outcome.failure_reason == OperationFailureReason.OPERATOR_KEY_FROZEN
        )
