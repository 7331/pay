"""The operator keys per chain (PLAN.md section 5, operator keys; 2026-10-13). Never logged.

- ``PAY_OPERATOR_PRIVATE_KEY_<CHAIN>`` (e.g. ``PAY_OPERATOR_PRIVATE_KEY_POLYGON``): the refund key. It pays refunds
  from its own small float and their gas, and every sweep's gas when no sweeper key is set.
- ``PAY_SWEEPER_PRIVATE_KEYS_<CHAIN>``: comma-separated sweeper keys, gas only; each sweep is signed by one of them.

No deposit can be moved anywhere but its destination, so a leaked key loses only what it holds (PLAN.md section 3).
"""

from eth_account import Account
from pydantic import Field, SecretStr, create_model
from pydantic_settings import BaseSettings, EnvSettingsSource, SettingsConfigDict

from app.payments.settlements.operator_keys import OperatorKeyRing

OPERATOR_KEY_VARIABLE_PREFIXES = ("PAY_OPERATOR_PRIVATE_KEY_", "PAY_SWEEPER_PRIVATE_KEYS_")

# The anvil forks' chain keys (Polygon's, and Arbitrum One's since 2026-10-14): the only chains a test-only hook is read for.
LOCAL_FORK_CHAIN_KEYS = frozenset({"local_fork", "local_arbitrum_fork"})


class OperatorKeyVariable(BaseSettings):
    """One operator key variable as written; empty, like unset, holds no key. ``SettlementConfigurationReader`` names
    the variable, which ends in the chain's key."""

    # Variable names are matched exactly, and a refused value is never shown.
    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore", hide_input_in_errors=True)

    secret: SecretStr = SecretStr("")


class ResolveFailureSettings(BaseSettings):
    """Test-only: the ``kind:status`` pairs ``SettlementConfigurationReader.read_e2e_failing_resolutions`` reads."""

    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")

    pairs: str = Field(default="", validation_alias="PAY_E2E_FAIL_AFTER_OPERATION_RESOLVE")


class SettlementConfigurationReader:
    """Reads the operator keys and the fork e2e's test hook from the environment (module docstring)."""

    def read_operator_key_variable(self, variable_name: str) -> SecretStr:
        """The settings class is made per variable, since a setting's variable name is fixed on its class."""
        variable_of_chain = create_model(
            OperatorKeyVariable.__name__,
            __base__=OperatorKeyVariable,
            secret=(SecretStr, Field(default=SecretStr(""), validation_alias=variable_name)),
        )
        return variable_of_chain().secret

    def read_operator_private_key(self, chain_key: str) -> SecretStr:
        """The refund key. Empty when unset: the watcher then refuses to start for that chain, the API never signs."""
        return self.read_operator_key_variable(f"PAY_OPERATOR_PRIVATE_KEY_{chain_key.upper()}")

    def read_sweeper_private_keys(self, chain_key: str) -> list[SecretStr]:
        """The sweeper keys, each its own ``SecretStr``; empty when unset (sweeps then use the refund key)."""
        joined = self.read_operator_key_variable(f"PAY_SWEEPER_PRIVATE_KEYS_{chain_key.upper()}").get_secret_value()
        return [SecretStr(private_key.strip()) for private_key in joined.split(",") if private_key.strip()]

    def read_operator_key_ring(self, chain_key: str) -> OperatorKeyRing | None:
        """The chain's keys from its environment variables; None without a refund key."""
        refund_private_key = self.read_operator_private_key(chain_key).get_secret_value()
        if not refund_private_key:
            return None
        return OperatorKeyRing(
            refund_account=Account.from_key(refund_private_key),
            sweeper_accounts=[
                Account.from_key(private_key.get_secret_value())
                for private_key in self.read_sweeper_private_keys(chain_key)
            ],
        )

    def find_set_operator_key_variable_names(self) -> list[str]:
        """The names (never the values) of every operator key variable set to something: the API refuses to start with
        any (lifespan/api_resources_opener.py)."""
        environment_variables = EnvSettingsSource(OperatorKeyVariable).env_vars
        return sorted(
            name
            for name, value in environment_variables.items()
            if name.startswith(OPERATOR_KEY_VARIABLE_PREFIXES) and value is not None and value.strip()
        )

    def read_e2e_failing_resolutions(self, chain_key: str) -> frozenset[tuple[str, str]]:
        """Test-only (e2e/polygon_fork_flow.py): ``PAY_E2E_FAIL_AFTER_OPERATION_RESOLVE`` names ``kind:status`` pairs,
        comma-separated (``refund:final,sweep:failed``), whose resolution raises after the operation's new status is
        written and before its invoice effect, so the fork run proves the two commit together. Read for the fork chains
        only; empty on every real chain."""
        if chain_key not in LOCAL_FORK_CHAIN_KEYS:
            return frozenset()
        return frozenset(
            (kind.strip(), status.strip())
            for pair in ResolveFailureSettings().pairs.split(",")
            if ":" in pair
            for kind, status in [pair.split(":", 1)]
        )
