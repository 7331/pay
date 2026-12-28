"""backend/chains.toml plus the per-deployment overrides: ``PAY_ENABLED_CHAINS``, ``PAY_RPC_URLS_<CHAIN>``,
``PAY_PRICE_RPC_URLS_<CHAIN>``, ``PAY_FACTORY_ADDRESS_<CHAIN>``, ``PAY_TREASURY_SAFE_ADDRESS_<CHAIN>`` and ``PAY_MONERO_NODES_<CHAIN>``."""

from pathlib import Path
import tomllib

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.payments.chains.chain_configuration_reader import ChainConfigurationReader
from app.payments.chains.models import ChainConfiguration

CHAINS_FILE = Path(__file__).resolve().parents[3] / "chains.toml"


class ChainsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAY_", extra="ignore")

    # Comma-separated keys of backend/chains.toml.
    enabled_chains: str = Field(default="polygon")


class EnabledChainsReader:
    def read_enabled_chains(self) -> list[ChainConfiguration]:
        """The enabled chains, in ``PAY_ENABLED_CHAINS`` order; an unknown key fails the start."""
        tables = tomllib.loads(CHAINS_FILE.read_text())["chains"]
        enabled_keys = [key.strip() for key in ChainsSettings().enabled_chains.split(",") if key.strip()]
        unknown_keys = [key for key in enabled_keys if key not in tables]
        if unknown_keys or not enabled_keys:
            raise ValueError(f"PAY_ENABLED_CHAINS names unknown chains {unknown_keys} (known: {sorted(tables)})")
        return [ChainConfigurationReader().read_chain(key, table=dict(tables[key])) for key in enabled_keys]
