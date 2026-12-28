from app.payments.invoices.models import RecoveredDeposit


class RecoveredDepositFactsService:
    """Answers what a deposit found again from its invoice id, destination and seed says of its log line."""

    def matches_logged_deposit_address(self, recovered_deposit: RecoveredDeposit) -> bool:
        return (
            recovered_deposit.logged_deposit_address is None
            or recovered_deposit.logged_deposit_address == recovered_deposit.deposit_address
        )
