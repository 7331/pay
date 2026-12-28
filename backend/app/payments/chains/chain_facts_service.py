from decimal import ROUND_CEILING, Decimal

from app.payments.chains.asset_facts_service import AssetFactsService
from app.payments.chains.models import (
    AssetConfiguration,
    ChainConfiguration,
    EVMChainConfiguration,
    MoneroChainConfiguration,
    TopUpRule,
)

# The coins a new invoice accepts until its maker ticks others or an account saves its own, where the chain lists them
# (the one copy of this list; the frontend keeps none).
DEFAULT_ACCEPTED_ASSET_SYMBOLS = ("POL", "ETH", "USDC", "USDT")

# Monero's target block time: 2 minutes.
MONERO_SECONDS_PER_BLOCK = 120


class ChainFactsService:
    """Answers what a chain's configuration implies: its assets by symbol, its fee limits in wei, its block counts, and
    whether it takes invoices or has a treasury."""

    def __init__(self) -> None:
        self.asset_facts_service = AssetFactsService()

    def takes_invoices(self, chain: ChainConfiguration) -> bool:
        """Whether a new invoice can be made on this chain right now."""
        match chain:
            case EVMChainConfiguration():
                return chain.factory_address is not None
            case MoneroChainConfiguration():
                # Always: an account with a Monero wallet on the chain makes XMR invoices and links;
                # signed out, or with no wallet, creation refuses (`chain_kind_not_supported`, `monero_wallet_missing`).
                return True
            case _:
                raise NotImplementedError

    def find_evm_chain_id(self, chain: ChainConfiguration) -> int | None:
        """The chain id the API shows; None on a chain that has none."""
        match chain:
            case EVMChainConfiguration():
                return chain.chain_id
            case MoneroChainConfiguration():
                return None
            case _:
                raise NotImplementedError

    def get_payer_finality_seconds(self, chain: ChainConfiguration) -> int:
        """How long a payment usually takes to count, as the payer's confirming screen says it."""
        match chain:
            case EVMChainConfiguration():
                return chain.expected_finality_seconds
            case MoneroChainConfiguration():
                return chain.confirmations_final * MONERO_SECONDS_PER_BLOCK
            case _:
                raise NotImplementedError

    def find_asset(self, chain: ChainConfiguration, *, symbol: str) -> AssetConfiguration | None:
        """Case-insensitive, so a request may say ``usdc.e`` or ``USDC.E`` for ``USDC.e``; configuration refuses two
        symbols that differ only in case."""
        folded_symbol = symbol.casefold()
        return next((asset for asset in chain.assets if asset.symbol.casefold() == folded_symbol), None)

    def get_native_asset(self, chain: ChainConfiguration) -> AssetConfiguration:
        return next(asset for asset in chain.assets if self.asset_facts_service.is_native(asset))

    def list_default_accepted_asset_symbols(self, chain: ChainConfiguration) -> list[str]:
        """``DEFAULT_ACCEPTED_ASSET_SYMBOLS`` this chain lists, in its order; the first asset when it lists none."""
        listed_defaults = [asset.symbol for asset in chain.assets if asset.symbol in DEFAULT_ACCEPTED_ASSET_SYMBOLS]
        return listed_defaults or [chain.assets[0].symbol]

    def order_accepted_asset_symbols(self, chain: ChainConfiguration, *, asset_symbols: list[str]) -> list[str]:
        """The chain's symbols among ``asset_symbols`` (case-insensitive), in the chain's order, each once; unknown
        ones dropped."""
        folded_symbols = {symbol.casefold() for symbol in asset_symbols}
        return [asset.symbol for asset in chain.assets if asset.symbol.casefold() in folded_symbols]

    def list_token_addresses(self, chain: EVMChainConfiguration) -> list[str]:
        return [asset.token_address for asset in chain.assets if asset.token_address is not None]

    def get_minimum_priority_fee_per_gas_wei(self, chain: EVMChainConfiguration) -> int:
        return int(chain.minimum_priority_fee_gwei.scaleb(9))

    def get_maximum_fee_per_gas_wei(self, chain: EVMChainConfiguration) -> int:
        return int(chain.maximum_fee_per_gas_gwei.scaleb(9))

    def count_blocks_in_seconds(self, chain: EVMChainConfiguration, *, seconds: float) -> int:
        """How many of this chain's blocks span ``seconds``, rounded up, at least 1."""
        return max(1, int((Decimal(str(seconds)) / chain.seconds_per_block).to_integral_value(ROUND_CEILING)))

    def has_enabled_treasury(self, chain: EVMChainConfiguration) -> bool:
        return chain.treasury.treasury_safe_address is not None and chain.treasury.allowance_module_address is not None

    def list_top_up_assets(self, chain: EVMChainConfiguration) -> list[AssetConfiguration]:
        """The native coin (gas) and every asset a top-up rule names, in the chain's order."""
        symbols = {self.get_native_asset(chain).symbol, *(rule.asset_symbol for rule in chain.treasury.top_up_rules)}
        return [asset for asset in chain.assets if asset.symbol in symbols]

    def list_top_up_rules(self, chain: EVMChainConfiguration, *, role: str) -> list[TopUpRule]:
        return [rule for rule in chain.treasury.top_up_rules if rule.role == role]
