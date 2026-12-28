"""backend/chains.toml plus the per-deployment overrides: ``PAY_ENABLED_CHAINS``, ``PAY_RPC_URLS_<CHAIN>``,
``PAY_PRICE_RPC_URLS_<CHAIN>``, ``PAY_FACTORY_ADDRESS_<CHAIN>``, ``PAY_TREASURY_SAFE_ADDRESS_<CHAIN>`` and ``PAY_MONERO_NODES_<CHAIN>``."""

from decimal import Decimal
from pathlib import Path
import tomllib
from urllib.parse import urlparse

from eth_utils import is_address, to_checksum_address
from pydantic import Field, TypeAdapter, ValidationError, create_model
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.payments.chains.asset_facts_service import AssetFactsService
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.enums import MoneroNetwork
from app.payments.chains.models import (
    AssetConfiguration,
    ChainConfiguration,
    EVMChainConfiguration,
    MoneroChainConfiguration,
    MoneroNodeConfiguration,
    TreasuryConfiguration,
)

CHAINS_FILE = Path(__file__).resolve().parents[3] / "chains.toml"
SUPPORTED_FINALITY_TAG = "finalized"
MONERO_ASSET_SYMBOL = "XMR"
MONERO_ASSET_DECIMALS = 12
MINIMUM_MONERO_NODE_OPERATORS = 2


class ChainsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAY_", extra="ignore")

    # Comma-separated keys of backend/chains.toml.
    enabled_chains: str = Field(default="polygon")


class ChainEnvironmentOverrides(BaseSettings):
    """One chain's per-deployment overrides as written; empty, like unset, keeps what chains.toml says.
    ``EnabledChainsReader`` names each field's variable, which ends in the chain's key."""

    # Variable names are matched exactly.
    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")

    rpc_urls: str = ""
    price_rpc_urls: str = ""
    factory_address: str = ""
    treasury_safe_address: str = ""
    monero_nodes: str = ""


class EnabledChainsReader:
    """Turns each enabled chain's chains.toml table and its environment overrides into its configuration, and raises for
    what this version cannot run."""

    def __init__(self) -> None:
        self.asset_facts_service = AssetFactsService()
        self.chain_facts_service = ChainFactsService()

    def read_enabled_chains(self) -> list[ChainConfiguration]:
        """The enabled chains, in ``PAY_ENABLED_CHAINS`` order; an unknown key fails the start."""
        tables = tomllib.loads(CHAINS_FILE.read_text())["chains"]
        enabled_keys = [key.strip() for key in ChainsSettings().enabled_chains.split(",") if key.strip()]
        if (unknown_keys := [key for key in enabled_keys if key not in tables]) or not enabled_keys:
            raise ValueError(f"PAY_ENABLED_CHAINS names unknown chains {unknown_keys} (known: {sorted(tables)})")
        return [self.read_chain(key, table=dict(tables[key])) for key in enabled_keys]

    def read_chain(self, chain_key: str, *, table: dict[str, object]) -> ChainConfiguration:
        """Dispatch on ``kind`` (``evm`` when absent); each kind's class rejects the other kind's fields."""
        match table.pop("kind", "evm"):
            case "evm":
                return self.read_evm_chain(chain_key, table=table)
            case "monero":
                return self.read_monero_chain(chain_key, table=table)
            case kind:
                raise ValueError(f"chains.{chain_key}: unknown kind {kind!r} (evm or monero)")

    def read_evm_chain(self, chain_key: str, *, table: dict[str, object]) -> EVMChainConfiguration:
        overrides = self.read_environment_overrides(chain_key)
        treasury = self.read_treasury(
            chain_key, table=table.pop("treasury"), safe_override=overrides.treasury_safe_address
        )
        assets = self.read_assets(chain_key, table=table)
        chain = EVMChainConfiguration.model_validate(
            {
                **table,
                "key": chain_key,
                "assets": assets,
                "treasury": treasury,
                "rpc_urls": self.split_urls(overrides.rpc_urls) or table["rpc_urls"],
                # Per deployment, so a fork stack can read live prices over public endpoints (chains.toml's
                # `price_rpc_urls`).
                "price_rpc_urls": self.split_urls(overrides.price_rpc_urls) or table["price_rpc_urls"],
                "factory_address": self.checksum_or_none(overrides.factory_address or str(table["factory_address"])),
                "eur_usd_feed": to_checksum_address(str(table["eur_usd_feed"])),
                "sequencer_uptime_feed": self.checksum_or_none(str(table.get("sequencer_uptime_feed", ""))),
            }
        )
        if chain.seconds_per_block <= 0 or chain.expected_finality_seconds < 0:
            raise ValueError(
                f"chains.{chain_key}: seconds_per_block must be above 0 and expected_finality_seconds not below"
            )
        if chain.finality_tag != SUPPORTED_FINALITY_TAG:
            raise ValueError(f"chains.{chain_key}: only finality_tag = {SUPPORTED_FINALITY_TAG!r} is supported")
        if sum(self.asset_facts_service.is_native(asset) for asset in chain.assets) != 1:
            raise ValueError(f"chains.{chain_key}: exactly one asset must be the native coin")
        if len({asset.symbol.casefold() for asset in chain.assets}) != len(chain.assets):
            raise ValueError(f"chains.{chain_key}: asset symbols must differ in more than case")
        for rule in chain.treasury.top_up_rules:
            if self.chain_facts_service.find_asset(chain, symbol=rule.asset_symbol) is None:
                raise ValueError(f"chains.{chain_key}.treasury.top_ups names unknown asset {rule.asset_symbol}")
            if not Decimal(0) <= rule.low_amount <= rule.target_amount:
                raise ValueError(
                    f"chains.{chain_key}.treasury.top_ups {rule.role} {rule.asset_symbol}: low above target"
                )
        return chain

    def read_monero_chain(self, chain_key: str, *, table: dict[str, object]) -> MoneroChainConfiguration:
        nodes_override = self.read_monero_nodes_override(chain_key, network=table.get("network"))
        chain = MoneroChainConfiguration.model_validate(
            {
                **table,
                "key": chain_key,
                "assets": self.read_assets(chain_key, table=table),
                "nodes": nodes_override or table["nodes"],
                "eur_usd_feed": to_checksum_address(str(table["eur_usd_feed"])),
                "sequencer_uptime_feed": self.checksum_or_none(str(table.get("sequencer_uptime_feed", ""))),
            }
        )
        if len({node.operator for node in chain.nodes}) < MINIMUM_MONERO_NODE_OPERATORS:
            raise ValueError(
                f"chains.{chain_key}: nodes must come from at least {MINIMUM_MONERO_NODE_OPERATORS} operators"
            )
        if len(chain.assets) != 1 or chain.assets[0].symbol != MONERO_ASSET_SYMBOL:
            raise ValueError(f"chains.{chain_key}: the one asset of a Monero chain is {MONERO_ASSET_SYMBOL}")
        if chain.assets[0].decimals != MONERO_ASSET_DECIMALS or chain.assets[0].token_address is not None:
            raise ValueError(
                f"chains.{chain_key}: {MONERO_ASSET_SYMBOL} has {MONERO_ASSET_DECIMALS} decimals, no token"
            )
        if not chain.price_rpc_urls:
            raise ValueError(f"chains.{chain_key}: a Monero chain is priced over price_rpc_urls")
        if chain.confirmations_final < 1:
            raise ValueError(f"chains.{chain_key}: confirmations_final must be at least 1")
        return chain

    def read_treasury(self, chain_key: str, *, table: object, safe_override: str) -> TreasuryConfiguration:
        try:
            treasury_table = TypeAdapter(dict[str, object]).validate_python(table, strict=True)
        except ValidationError as error:
            raise TypeError(f"chains.{chain_key}.treasury is not a table") from error
        address_fields = [
            "safe_singleton_address",
            "safe_proxy_factory_address",
            "safe_fallback_handler_address",
            "safe_multi_send_call_only_address",
        ]
        treasury = TreasuryConfiguration.model_validate(
            {
                **{key: value for key, value in treasury_table.items() if key != "top_ups"},
                "treasury_safe_address": self.checksum_or_none(
                    safe_override or str(treasury_table["treasury_safe_address"])
                ),
                "allowance_module_address": self.checksum_or_none(str(treasury_table["allowance_module_address"])),
                **{field: to_checksum_address(str(treasury_table[field])) for field in address_fields},
                "top_up_rules": treasury_table.get("top_ups", []),
            }
        )
        if treasury.treasury_safe_address is not None and treasury.allowance_module_address is None:
            raise ValueError(
                f"chains.{chain_key}: a treasury Safe needs the Allowance Module, not deployed on this chain"
            )
        return treasury

    def read_assets(self, chain_key: str, *, table: dict[str, object]) -> list[AssetConfiguration]:
        try:
            asset_tables = TypeAdapter(list).validate_python(table.pop("assets"), strict=True)
        except ValidationError as error:
            raise TypeError(f"chains.{chain_key}.assets is not a list") from error
        # An asset without its own feed limits takes the chain's (``AssetConfiguration``).
        chain_feed_limits = {
            "price_feed_heartbeat_seconds": table["price_feed_heartbeat_seconds"],
            "maximum_price_age_seconds": table["maximum_price_age_seconds"],
        }
        return [
            AssetConfiguration.model_validate(
                {
                    **chain_feed_limits,
                    **asset,
                    "token_address": self.checksum_or_none(str(asset["token_address"])),
                    "usd_feed": to_checksum_address(str(asset["usd_feed"])),
                }
            )
            for asset in asset_tables
        ]

    def read_monero_nodes_override(self, chain_key: str, *, network: object) -> list[MoneroNodeConfiguration]:
        """``PAY_MONERO_NODES_<CHAIN>`` as ``url=operator`` pairs with commas between them, or chains.toml's ``nodes``
        when it is empty. Two hosts of one operator must carry the same name, because the cross-check counts operators.
        Mainnet takes https only, and stagenet http too, since some of its nodes have nothing else."""
        variable_name = f"PAY_MONERO_NODES_{chain_key.upper()}"
        allowed_schemes = {"https"} if network == MoneroNetwork.MAINNET else {"https", "http"}
        nodes: list[MoneroNodeConfiguration] = []
        # Errors name an entry by its position, never its text: a URL may carry credentials.
        for position, entry in enumerate(self.read_environment_overrides(chain_key).monero_nodes.split(","), start=1):
            if not entry.strip():
                continue
            node_url, separator, operator = (part.strip() for part in entry.rpartition("="))
            if not separator or not operator or not node_url:
                raise ValueError(f"{variable_name}: entry {position} is not url=operator")
            parsed_url = urlparse(node_url)
            if parsed_url.scheme not in allowed_schemes or not parsed_url.hostname or parsed_url.query:
                raise ValueError(
                    f"{variable_name}: entry {position} needs a {' or '.join(sorted(allowed_schemes))} URL with a host"
                    " and no query"
                )
            nodes.append(MoneroNodeConfiguration(url=node_url, operator=operator))
        return nodes

    def read_environment_overrides(self, chain_key: str) -> ChainEnvironmentOverrides:
        """The settings class is made per chain, since a setting's variable name is fixed on its class."""
        environment_key = chain_key.upper()
        overrides_of_chain = create_model(
            ChainEnvironmentOverrides.__name__,
            __base__=ChainEnvironmentOverrides,
            rpc_urls=(str, Field(default="", validation_alias=f"PAY_RPC_URLS_{environment_key}")),
            price_rpc_urls=(str, Field(default="", validation_alias=f"PAY_PRICE_RPC_URLS_{environment_key}")),
            factory_address=(str, Field(default="", validation_alias=f"PAY_FACTORY_ADDRESS_{environment_key}")),
            treasury_safe_address=(
                str,
                Field(default="", validation_alias=f"PAY_TREASURY_SAFE_ADDRESS_{environment_key}"),
            ),
            monero_nodes=(str, Field(default="", validation_alias=f"PAY_MONERO_NODES_{environment_key}")),
        )
        return overrides_of_chain()

    def split_urls(self, joined_urls: str) -> list[str]:
        return [url.strip() for url in joined_urls.split(",") if url.strip()]

    def checksum_or_none(self, address: str) -> str | None:
        if not address:
            return None
        if not is_address(address):
            raise ValueError(f"{address!r} is not an address")
        return to_checksum_address(address)
