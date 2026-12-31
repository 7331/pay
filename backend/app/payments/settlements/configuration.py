"""The operator keys per chain, never logged: ``PAY_OPERATOR_PRIVATE_KEY_<CHAIN>`` is the refund key and
``PAY_SWEEPER_PRIVATE_KEYS_<CHAIN>`` the sweepers, with commas between them. A leaked key loses
what it holds and at most a day's allowance from the treasury Safe, never a deposit."""

from datetime import timedelta

from eth_account import Account
from eth_account.signers.local import LocalAccount
from pydantic import Field, SecretStr, create_model
from pydantic_settings import BaseSettings, EnvSettingsSource, SettingsConfigDict

from app.payments.chains.enums import OperatorKeyRole

GAS_LIMIT_MARGIN_FLAT = 10_000
NATIVE_TRANSFER_GAS = 21_000
TOP_UP_RETRY_AFTER_FAILURE = timedelta(minutes=30)


OPERATOR_KEY_VARIABLE_PREFIXES = ("PAY_OPERATOR_PRIVATE_KEY_", "PAY_SWEEPER_PRIVATE_KEYS_")

# The anvil forks' chain keys (Polygon's, and Arbitrum One's since 2026-10-14): the only chains a test-only hook is read
# for.
LOCAL_FORK_CHAIN_KEYS = frozenset({"local_fork", "local_arbitrum_fork"})


class OperatorKeyRing:
    """One chain's signing accounts, which only the watcher and the CLI may hold."""

    def __init__(self, *, refund_account: LocalAccount, sweeper_accounts: list[LocalAccount]) -> None:
        self.refund_account = refund_account
        self.sweeper_accounts = sweeper_accounts
        self.accounts_by_address: dict[str, LocalAccount] = {
            account.address: account for account in [refund_account, *sweeper_accounts]
        }
        if len(self.accounts_by_address) != 1 + len(sweeper_accounts):
            raise ValueError("a sweeper key repeats another operator key of the chain")
        # What the other processes and reads need of a key: its address and its role, the refund key first.
        self.addresses: dict[str, OperatorKeyRole] = {
            refund_account.address: OperatorKeyRole.REFUND,
            **{account.address: OperatorKeyRole.SWEEPER for account in sweeper_accounts},
        }


class OperatorKeyVariable(BaseSettings):
    """One operator key variable as written; empty, like unset, holds no key. ``read_operator_key_ring`` names the
    variable, which ends in the chain's key."""

    # Variable names are matched exactly, and an invalid value is never shown.
    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore", hide_input_in_errors=True)

    secret: SecretStr = SecretStr("")


class ResolveFailureSettings(BaseSettings):
    """Test-only: the ``kind:status`` pairs ``read_e2e_failing_resolutions`` reads."""

    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")

    failing_kind_status_pairs: str = Field(default="", validation_alias="PAY_E2E_FAIL_AFTER_OPERATION_RESOLVE")


def read_operator_key_variable(variable_name: str) -> SecretStr:
    """The settings class is made per variable, since a setting's variable name is fixed on its class."""
    variable_of_chain = create_model(
        OperatorKeyVariable.__name__,
        __base__=OperatorKeyVariable,
        secret=(SecretStr, Field(default=SecretStr(""), validation_alias=variable_name)),
    )
    return variable_of_chain().secret


def read_operator_key_ring(chain_key: str) -> OperatorKeyRing | None:
    """The chain's keys from its environment variables; None without a refund key: the watcher then does not start
    for that chain, and the API never signs. Without sweeper keys the refund key sweeps."""
    if not (
        refund_private_key := read_operator_key_variable(
            f"PAY_OPERATOR_PRIVATE_KEY_{chain_key.upper()}"
        ).get_secret_value()
    ):
        return None
    sweeper_private_keys = read_operator_key_variable(f"PAY_SWEEPER_PRIVATE_KEYS_{chain_key.upper()}")
    return OperatorKeyRing(
        refund_account=Account.from_key(refund_private_key),
        sweeper_accounts=[
            Account.from_key(private_key.strip())
            for private_key in sweeper_private_keys.get_secret_value().split(",")
            if private_key.strip()
        ],
    )


def find_set_operator_key_variable_names() -> list[str]:
    """The names (never the values) of every operator key variable set to something: the API does not start with
    any (lifespan/lifespan.py)."""
    environment_variables = EnvSettingsSource(OperatorKeyVariable).env_vars
    return sorted(
        name
        for name, value in environment_variables.items()
        if name.startswith(OPERATOR_KEY_VARIABLE_PREFIXES) and value is not None and value.strip()
    )


def read_e2e_failing_resolutions(chain_key: str) -> frozenset[tuple[str, str]]:
    """Test-only (e2e/polygon_fork_flow.py): ``PAY_E2E_FAIL_AFTER_OPERATION_RESOLVE`` names ``kind:status`` pairs,
    comma-separated (``refund:final,sweep:failed``), whose resolution raises after the operation's new status is
    written and before its invoice effect, so the fork run proves the two commit together. Read for the fork chains
    only; empty on every real chain."""
    if chain_key not in LOCAL_FORK_CHAIN_KEYS:
        return frozenset()
    return frozenset(
        (kind.strip(), status.strip())
        for pair in ResolveFailureSettings().failing_kind_status_pairs.split(",")
        if ":" in pair
        for kind, status in [pair.split(":", 1)]
    )
