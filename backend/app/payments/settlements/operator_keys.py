from eth_account.signers.local import LocalAccount

from app.payments.chains.enums import OperatorKeyRole


class OperatorKeyRing:
    """One chain's signing accounts, which only the watcher and the CLI may hold."""

    def __init__(self, *, refund_account: LocalAccount, sweeper_accounts: list[LocalAccount]) -> None:
        self.refund_account = refund_account
        self.sweeper_accounts = sweeper_accounts
        self.accounts_by_address = {account.address: account for account in [refund_account, *sweeper_accounts]}
        if len(self.accounts_by_address) != 1 + len(sweeper_accounts):
            raise ValueError("a sweeper key repeats another operator key of the chain")
        # What the other processes and reads need of a key: its address and its role, the refund key first.
        self.addresses: dict[str, OperatorKeyRole] = {
            refund_account.address: OperatorKeyRole.REFUND,
            **{account.address: OperatorKeyRole.SWEEPER for account in sweeper_accounts},
        }

    def find_account(self, address: str) -> LocalAccount | None:
        return self.accounts_by_address.get(address)
