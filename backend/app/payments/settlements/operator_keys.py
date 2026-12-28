"""A chain's operator keys: one refund key and the sweepers. ``OperatorKeyRing`` holds the
accounts that sign, so only the watcher and the CLI may open it, while ``OperatorKeyAddresses`` has just their
addresses."""

from datetime import datetime

from eth_account.signers.local import LocalAccount
from pydantic import BaseModel, ConfigDict

from app.payments.chains.enums import OperatorKeyRole
from app.payments.settlements.enums import OperatorKeyStatus


class OperatorKeyAddresses(BaseModel):
    model_config = ConfigDict(frozen=True)

    refund_key_address: str
    sweeper_key_addresses: list[str]


class OperatorKeyStateValue(BaseModel):
    model_config = ConfigDict(frozen=True)

    key_id: int
    chain_key: str
    operator_address: str
    role: OperatorKeyRole
    status: OperatorKeyStatus
    reason: str
    changed_at: datetime


class OperatorKeyRing:
    """One chain's signing accounts."""

    def __init__(self, *, refund_account: LocalAccount, sweeper_accounts: list[LocalAccount]) -> None:
        self.refund_account = refund_account
        self.sweeper_accounts = sweeper_accounts
        self.accounts_by_address = {account.address: account for account in [refund_account, *sweeper_accounts]}
        if len(self.accounts_by_address) != 1 + len(sweeper_accounts):
            raise ValueError("a sweeper key repeats another operator key of the chain")
        self.addresses = OperatorKeyAddresses(
            refund_key_address=refund_account.address,
            sweeper_key_addresses=[account.address for account in sweeper_accounts],
        )

    def find_account(self, address: str) -> LocalAccount | None:
        return self.accounts_by_address.get(address)
