"""Which chains run and what a deployment overrides per chain."""

from pydantic_settings import BaseSettings, SettingsConfigDict

# 12 hours, as Cryptomus.
# constant: the request models need it in Field(le=...) while their file loads, and schedules wait exactly this long
MAXIMUM_INVOICE_LIFETIME_SECONDS = 12 * 60 * 60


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
