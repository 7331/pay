"""Which chains run, what a deployment overrides per chain, and the limits every chain shares."""

from decimal import Decimal

from pydantic_settings import BaseSettings, SettingsConfigDict

# A tick runs every poll interval (1-2 s) and gives up after 90 s; a minute with no completed
# tick means every endpoint is failing or the loop is stuck.
WATCHER_HEARTBEAT_MAXIMUM_AGE_SECONDS = 60
# When the operator is alerted and payers are told: twice the container healthcheck's limit, so a deploy that recreates
# the watcher (about a minute with its lock and RPC checks) does neither, and a watcher down for two minutes does both.
CHAIN_DELAYED_AFTER_SECONDS = 120
# The watcher counts as healthy on a Monero chain while the sidecar answered within this many poll intervals.
MONERO_HEARTBEAT_MAXIMUM_POLL_INTERVALS = 3
# 30 minutes by default; 5 minutes to 12 hours, as Cryptomus.
DEFAULT_INVOICE_LIFETIME_SECONDS = 30 * 60
MAXIMUM_INVOICE_LIFETIME_SECONDS = 12 * 60 * 60
# Paid once the shortfall is at most this share of the amount (Cryptomus `accuracy_payment_percent`); 0 to 5.
DEFAULT_ACCURACY_PERCENT = Decimal("1.0")


class ChainsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAY_", extra="ignore")

    # Comma-separated keys of backend/chains.toml. No chain is on by default, and none at all is fine.
    enabled_chains: str = ""


class ChainEnvironmentOverrides(BaseSettings):
    """One chain's per-deployment overrides as written; empty, like unset, keeps what chains.toml says.
    ``read_environment_overrides`` names each field's variable, which ends in the chain's key."""

    # Variable names are matched exactly.
    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")

    rpc_urls: str = ""
    trusted_rpc_urls: str = ""
    price_rpc_urls: str = ""
    factory_address: str = ""
    treasury_safe_address: str = ""
    monero_nodes: str = ""
    trusted_monero_node_urls: str = ""
