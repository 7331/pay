"""backend/chains.toml plus the per-deployment overrides: ``PAY_ENABLED_CHAINS``, ``PAY_RPC_URLS_<CHAIN>``,
``PAY_TRUSTED_RPC_URLS_<CHAIN>``, ``PAY_PRICE_RPC_URLS_<CHAIN>``, ``PAY_FACTORY_ADDRESS_<CHAIN>``,
``PAY_TREASURY_SAFE_ADDRESS_<CHAIN>``, ``PAY_MONERO_NODES_<CHAIN>`` and ``PAY_TRUSTED_MONERO_NODE_URLS_<CHAIN>``."""

from decimal import Decimal
import ipaddress
from pathlib import Path
import tomllib
from urllib.parse import urlparse

from eth_utils import is_address, to_checksum_address
from pydantic import Field, TypeAdapter, ValidationError, create_model
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.infrastructure.evm_rpc_api.endpoint import find_rpc_provider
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
MINIMUM_RPC_PROVIDERS = 2
# The scanner (xmr-scanner/src/configuration.rs) names a trusted node's operator the same.
TRUSTED_MONERO_NODE_OPERATOR = "trusted"


class ChainsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAY_", extra="ignore")

    # Comma-separated keys of backend/chains.toml. No chain is on by default, and none at all is fine.
    enabled_chains: str = ""


class ChainEnvironmentOverrides(BaseSettings):
    """One chain's per-deployment overrides as written; empty, like unset, keeps what chains.toml says.
    ``EnabledChainsReader`` names each field's variable, which ends in the chain's key."""

    # Variable names are matched exactly.
    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")

    rpc_urls: str = ""
    trusted_rpc_urls: str = ""
    price_rpc_urls: str = ""
    factory_address: str = ""
    treasury_safe_address: str = ""
    monero_nodes: str = ""
    trusted_monero_node_urls: str = ""


def is_private_or_encrypted(node_url: str) -> bool:
    """A trusted node is believed alone, so nobody on the way may change its answers: https, or a host no public
    network reaches (a private address, or a name without a dot such as a compose service)."""
    parsed_url = urlparse(node_url)
    if not parsed_url.hostname:
        return False
    if parsed_url.scheme != "http":
        return parsed_url.scheme == "https"
    try:
        return ipaddress.ip_address(parsed_url.hostname).is_private
    except ValueError:
        return "." not in parsed_url.hostname


class EnabledChainsReader:
    """Turns each enabled chain's chains.toml table and its environment overrides into its configuration, and raises for
    what this version cannot run."""

    def read_enabled_chains(self) -> list[ChainConfiguration]:
        """The enabled chains, in ``PAY_ENABLED_CHAINS`` order; an unknown key fails the start."""
        tables = tomllib.loads(CHAINS_FILE.read_text())["chains"]
        enabled_keys = self.list_enabled_keys()
        if unknown_keys := [key for key in enabled_keys if key not in tables]:
            raise ValueError(f"PAY_ENABLED_CHAINS names unknown chains {unknown_keys} (known: {sorted(tables)})")
        return [
            self.read_chain(key, table=dict(tables[key]), overrides=self.read_environment_overrides(key))
            for key in enabled_keys
        ]

    def read_switched_off_chains(self) -> list[ChainConfiguration]:
        """Every other chain of chains.toml as it stands there: a chain's overrides may have gone bad or away since it
        was switched off, and only its names, coins and decimals are read."""
        enabled_keys = self.list_enabled_keys()
        return [
            self.read_chain(key, table=dict(table), overrides=ChainEnvironmentOverrides())
            for key, table in tomllib.loads(CHAINS_FILE.read_text())["chains"].items()
            if key not in enabled_keys
        ]

    def list_enabled_keys(self) -> list[str]:
        return [key.strip() for key in ChainsSettings().enabled_chains.split(",") if key.strip()]

    def read_chain(
        self, chain_key: str, *, table: dict[str, object], overrides: ChainEnvironmentOverrides
    ) -> ChainConfiguration:
        """Dispatch on ``kind`` (``evm`` when absent); each kind's class rejects the other kind's fields."""
        match table.pop("kind", "evm"):
            case "evm":
                return self.read_evm_chain(chain_key, table=table, overrides=overrides)
            case "monero":
                return self.read_monero_chain(chain_key, table=table, overrides=overrides)
            case kind:
                raise ValueError(f"chains.{chain_key}: unknown kind {kind!r} (evm or monero)")

    def read_evm_chain(
        self, chain_key: str, *, table: dict[str, object], overrides: ChainEnvironmentOverrides
    ) -> EVMChainConfiguration:
        treasury = self.read_treasury(
            chain_key, table=table.pop("treasury"), safe_override=overrides.treasury_safe_address
        )
        assets = self.read_assets(chain_key, table=table)
        if trusted_rpc_urls := self.split_urls(overrides.trusted_rpc_urls):
            table["trusted_rpc_urls"] = trusted_rpc_urls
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
                "factory_address": self.checksum_or_none(overrides.factory_address or table["factory_address"]),
                "eur_usd_feed": to_checksum_address(str(table["eur_usd_feed"])),
                "sequencer_uptime_feed": self.checksum_or_none(table.get("sequencer_uptime_feed")),
            }
        )
        if chain.seconds_per_block <= 0 or chain.expected_finality_seconds < 0:
            raise ValueError(
                f"chains.{chain_key}: seconds_per_block must be above 0 and expected_finality_seconds not below"
            )
        self.raise_if_nodes_cannot_confirm_money(chain)
        if chain.finality_tag != SUPPORTED_FINALITY_TAG:
            raise ValueError(f"chains.{chain_key}: only finality_tag = {SUPPORTED_FINALITY_TAG!r} is supported")
        if sum(asset.token_address is None for asset in chain.assets) != 1:
            raise ValueError(f"chains.{chain_key}: exactly one asset must be the native coin")
        if len({asset.symbol.casefold() for asset in chain.assets}) != len(chain.assets):
            raise ValueError(f"chains.{chain_key}: asset symbols must differ in more than case")
        for rule in chain.treasury.top_up_rules:
            if rule.asset_symbol not in {asset.symbol for asset in chain.assets}:
                raise ValueError(f"chains.{chain_key}.treasury.top_ups names unknown asset {rule.asset_symbol}")
            if not Decimal(0) <= rule.low_amount <= rule.target_amount:
                raise ValueError(
                    f"chains.{chain_key}.treasury.top_ups {rule.role} {rule.asset_symbol}: low above target"
                )
        return chain

    def raise_if_nodes_cannot_confirm_money(self, chain: EVMChainConfiguration) -> None:
        variable_name = f"PAY_TRUSTED_RPC_URLS_{chain.key.upper()}"
        # Named by position, never by text: a URL may carry a key.
        for position, trusted_rpc_url in enumerate(chain.trusted_rpc_urls, start=1):
            if not is_private_or_encrypted(trusted_rpc_url):
                raise ValueError(f"{variable_name}: entry {position} needs https, or a host on a private network")
        providers = {find_rpc_provider(rpc_url) for rpc_url in chain.rpc_urls}
        if not chain.trusted_rpc_urls and len(providers) < MINIMUM_RPC_PROVIDERS:
            raise ValueError(
                f"chains.{chain.key}: RPC URLs must come from at least {MINIMUM_RPC_PROVIDERS} providers, or name your "
                f"own node in {variable_name}"
            )

    def read_monero_chain(
        self, chain_key: str, *, table: dict[str, object], overrides: ChainEnvironmentOverrides
    ) -> MoneroChainConfiguration:
        nodes_override = self.read_monero_nodes_override(
            chain_key, joined_nodes=overrides.monero_nodes, network=table.get("network")
        )
        trusted_nodes = self.read_trusted_monero_nodes(chain_key, joined_urls=overrides.trusted_monero_node_urls)
        chain = MoneroChainConfiguration.model_validate(
            {
                **table,
                "key": chain_key,
                "assets": self.read_assets(chain_key, table=table),
                "nodes": [
                    *trusted_nodes,
                    *(nodes_override or TypeAdapter(list[MoneroNodeConfiguration]).validate_python(table["nodes"])),
                ],
                "eur_usd_feed": to_checksum_address(str(table["eur_usd_feed"])),
                "sequencer_uptime_feed": self.checksum_or_none(table.get("sequencer_uptime_feed")),
            }
        )
        if not trusted_nodes and len({node.operator for node in chain.nodes}) < MINIMUM_MONERO_NODE_OPERATORS:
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
                    safe_override or treasury_table["treasury_safe_address"]
                ),
                "allowance_module_address": self.checksum_or_none(treasury_table["allowance_module_address"]),
                **{field: to_checksum_address(str(treasury_table[field])) for field in address_fields},
                "top_up_rules": treasury_table["top_ups"],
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

    def read_monero_nodes_override(
        self, chain_key: str, *, joined_nodes: str, network: object
    ) -> list[MoneroNodeConfiguration]:
        """``PAY_MONERO_NODES_<CHAIN>`` as ``url=operator`` pairs with commas between them, or an empty list when
        it is empty (chains.toml's ``nodes`` then apply). Two hosts of one operator must carry the same name, because the
        cross-check counts operators. Mainnet takes https only, and stagenet http too, since some of its nodes have
        nothing else."""
        variable_name = f"PAY_MONERO_NODES_{chain_key.upper()}"
        allowed_schemes = {"https"} if network == MoneroNetwork.MAINNET else {"https", "http"}
        nodes: list[MoneroNodeConfiguration] = []
        # Errors name an entry by its position, never its text: a URL may carry credentials.
        for position, entry in enumerate(joined_nodes.split(","), start=1):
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

    def read_trusted_monero_nodes(self, chain_key: str, *, joined_urls: str) -> list[MoneroNodeConfiguration]:
        """``PAY_TRUSTED_MONERO_NODE_URLS_<CHAIN>``: the operator's own nodes, in failover order before all others."""
        node_urls = self.split_urls(joined_urls)
        for position, node_url in enumerate(node_urls, start=1):
            if not is_private_or_encrypted(node_url) or urlparse(node_url).query:
                raise ValueError(
                    f"PAY_TRUSTED_MONERO_NODE_URLS_{chain_key.upper()}: entry {position} needs https, or a host on a "
                    "private network, and no query"
                )
        return [
            MoneroNodeConfiguration(url=node_url, operator=TRUSTED_MONERO_NODE_OPERATOR, is_trusted=True)
            for node_url in node_urls
        ]

    def read_environment_overrides(self, chain_key: str) -> ChainEnvironmentOverrides:
        """The settings class is made per chain, since a setting's variable name is fixed on its class."""
        environment_key = chain_key.upper()
        overrides_of_chain = create_model(
            ChainEnvironmentOverrides.__name__,
            __base__=ChainEnvironmentOverrides,
            rpc_urls=(str, Field(default="", validation_alias=f"PAY_RPC_URLS_{environment_key}")),
            trusted_rpc_urls=(str, Field(default="", validation_alias=f"PAY_TRUSTED_RPC_URLS_{environment_key}")),
            price_rpc_urls=(str, Field(default="", validation_alias=f"PAY_PRICE_RPC_URLS_{environment_key}")),
            factory_address=(str, Field(default="", validation_alias=f"PAY_FACTORY_ADDRESS_{environment_key}")),
            treasury_safe_address=(
                str,
                Field(default="", validation_alias=f"PAY_TREASURY_SAFE_ADDRESS_{environment_key}"),
            ),
            monero_nodes=(str, Field(default="", validation_alias=f"PAY_MONERO_NODES_{environment_key}")),
            trusted_monero_node_urls=(
                str,
                Field(default="", validation_alias=f"PAY_TRUSTED_MONERO_NODE_URLS_{environment_key}"),
            ),
        )
        return overrides_of_chain()

    def split_urls(self, joined_urls: str) -> list[str]:
        return [url.strip() for url in joined_urls.split(",") if url.strip()]

    def checksum_or_none(self, address: object) -> str | None:
        if not address:
            return None
        if not is_address(address):
            raise ValueError(f"{address!r} is not an address")
        return to_checksum_address(str(address))
