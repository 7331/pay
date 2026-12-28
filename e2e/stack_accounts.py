"""The keys an e2e stack signs with."""

import secrets

from eth_account import Account
from eth_account.signers.local import LocalAccount
from eth_utils import keccak

# anvil's public dev keys (mnemonic "test test ... junk"); #0 is the operator, #1 deploys the factory.
DEV_PRIVATE_KEYS = [
    "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80",
    "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d",
]
DEV_ADDRESSES = [Account.from_key(private_key).address for private_key in DEV_PRIVATE_KEYS]


class StackAccounts:
    """Payers and third parties are fresh keys signed for locally: on a Polygon fork the dev accounts are locked
    ("No Signer available") and carry EIP-7702 delegations sweeper bots set on mainnet. Each made before the stack
    starts gets the native coin of every fork when it does (ForkStack.warm_fork_state).

    The keys follow from ``seed`` in the order they are made, a fresh one when it is empty. Parallel stacks share the
    run's seed: each new address costs the forked endpoint a few reads, and the same ones are read once for all."""

    def __init__(self, seed: str) -> None:
        self.seed = seed or secrets.token_hex(32)
        self.by_address: dict[str, LocalAccount] = {}
        # The sweeper pool (PAY_SWEEPER_PRIVATE_KEYS_LOCAL_FORK, 2026-10-13): fresh keys, so a scenario can also sign
        # with one directly (a key used elsewhere).
        self.sweepers = [self.create() for _ in range(3)]
        # The treasury Safe's owner, whose key reaches the CLI by its variable's name only
        # (``treasury execute-setup --owner-key-environment-variable``).
        self.treasury_owner = self.create()
        self.treasury_owner_key_setting = "PAY_E2E_TREASURY_OWNER_PRIVATE_KEY"

    def create(self) -> LocalAccount:
        account = Account.from_key(keccak(text=f"{self.seed}:{len(self.by_address)}"))
        self.add(account)
        return account

    def add(self, *accounts: LocalAccount) -> None:
        self.by_address.update({account.address: account for account in accounts})

    def format_private_key(self, account: LocalAccount) -> str:
        return "0x" + account.key.hex().removeprefix("0x")
