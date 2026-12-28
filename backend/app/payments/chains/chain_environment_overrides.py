from pydantic_settings import BaseSettings, SettingsConfigDict


class ChainEnvironmentOverrides(BaseSettings):
    """One chain's per-deployment overrides as written; empty, like unset, keeps what chains.toml says.
    ``ChainConfigurationReader`` names each field's variable, which ends in the chain's key."""

    # Variable names are matched exactly.
    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")

    rpc_urls: str = ""
    price_rpc_urls: str = ""
    factory_address: str = ""
    treasury_safe_address: str = ""
    monero_nodes: str = ""
