"""The keys the live Polygon run signs with."""

from eth_account import Account
from eth_account.signers.local import LocalAccount
from eth_utils import keccak


class PolygonLiveAccounts:
    """The operator and the throwaway payers derived from its key. No key is ever printed; an address is."""

    def __init__(self, operator_private_key: str) -> None:
        self.operator: LocalAccount = Account.from_key(operator_private_key)
        self.payer = self.derive_payer(0)
        # The two-senders scenario's second payer, funded from the payer; its leftover goes back at the end too.
        self.second_payer = self.derive_payer(1)

    def derive_payer(self, index: int) -> LocalAccount:
        """The same each run, so a crashed run's leftover is returned by the next one (2026-10-09: a random in-memory
        key would strand it)."""
        seed = bytes(self.operator.key) + f"pay-7331 live e2e payer {index}".encode()
        return Account.from_key(keccak(seed))
