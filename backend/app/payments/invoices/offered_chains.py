from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import AssetConfiguration, ChainConfiguration, MoneroChainConfiguration
from app.payments.chains.service import ChainsService
from app.payments.invoices.enums import FiatCurrency
from app.shared.api_refusal_builder import ApiRefusalBuilder
from app.shared.enums import ApiErrorCode

FIAT_CURRENCIES = frozenset(fiat_currency.value for fiat_currency in FiatCurrency)


class OfferedChainsResolver:
    """Which chains and coins an invoice or a quantity link offers (PLAN.md section 15), resolved from a request.

    One chain keeps every rule of before. Several (EVM only: a Monero invoice needs its receiver's view key and is made on
    its own) offer the same coin list filtered to each chain: a chain the maker named that has none of the coins is
    refused; a chain the gateway filled in for them (``defaulted_chains``) that has none, or that cannot be reached, is
    left out.
    """

    def __init__(self, chains_service: ChainsService) -> None:
        self.chains_service = chains_service
        self.chain_facts_service = ChainFactsService()

    def resolve_offered_assets(
        self,
        *,
        chain_keys: list[str],
        asset_symbols: list[str],
        assets_by_chain: dict[str, list[str]] | None,
        defaulted_chains: bool,
    ) -> dict[str, list[AssetConfiguration]]:
        """Each offered chain's coins, in the order of ``chain_keys``; the first chain is the one an old client sees until
        the payer picks. A chain named in ``assets_by_chain`` takes exactly that list (each coin must exist there, at
        least one); any other takes the coins of ``asset_symbols`` it lists (case-insensitive, a repeat dropped, first
        mention kept)."""
        if not asset_symbols and not assets_by_chain:
            raise ApiRefusalBuilder().build(ApiErrorCode.VALIDATION_ERROR, message="assets: tick at least one coin")
        chains = [self.chains_service.get_chain(chain_key) for chain_key in dict.fromkeys(chain_keys)]
        explicit_by_chain = assets_by_chain or {}
        self.check_offered_chains_combination(chains, explicit_by_chain=explicit_by_chain, asset_symbols=asset_symbols)
        offered: dict[str, list[AssetConfiguration]] = {}
        for chain in chains:
            chain_assets = self.select_offered_chain_assets(
                chain=chain,
                explicit_by_chain=explicit_by_chain,
                asset_symbols=asset_symbols,
                is_only_chain=len(chains) == 1,
            )
            if chain_assets:
                offered[chain.key] = list(chain_assets.values())
            elif not defaulted_chains:
                raise ApiRefusalBuilder().build(
                    ApiErrorCode.VALIDATION_ERROR, message=f"assets: none of these coins is accepted on {chain.key}"
                )
        if not offered:
            raise ApiRefusalBuilder().build(ApiErrorCode.VALIDATION_ERROR, message="assets: tick at least one coin")
        return offered

    def check_offered_chains_combination(
        self, chains: list[ChainConfiguration], *, explicit_by_chain: dict[str, list[str]], asset_symbols: list[str]
    ) -> None:
        """Refuses Monero beside another chain, an ``assets_by_chain`` key that is not an offered chain, and (with several
        chains) a shared coin that none of the chains without their own list has."""
        if len(chains) > 1 and any(self.is_monero_chain(chain) for chain in chains):
            raise ApiRefusalBuilder().build(
                ApiErrorCode.VALIDATION_ERROR,
                message="chains: a Monero invoice is made on its own, not beside other chains",
            )
        offered_chain_keys = {chain.key for chain in chains}
        for explicit_chain_key in explicit_by_chain:
            if explicit_chain_key not in offered_chain_keys:
                raise ApiRefusalBuilder().build(
                    ApiErrorCode.VALIDATION_ERROR,
                    message=f"assets_by_chain: {explicit_chain_key} is not one of the offered chains",
                )
        shared_chains = [chain for chain in chains if chain.key not in explicit_by_chain]
        for symbol in asset_symbols:
            if (
                len(chains) > 1
                and shared_chains
                and not any(self.chain_facts_service.find_asset(chain, symbol=symbol) for chain in shared_chains)
            ):
                raise ApiRefusalBuilder().build(
                    ApiErrorCode.ASSET_NOT_SUPPORTED,
                    message=f"asset {symbol!r} is not configured on any of the offered chains",
                )

    def select_offered_chain_assets(
        self,
        *,
        chain: ChainConfiguration,
        explicit_by_chain: dict[str, list[str]],
        asset_symbols: list[str],
        is_only_chain: bool,
    ) -> dict[str, AssetConfiguration]:
        """One chain's coins by symbol: its own ``assets_by_chain`` list (each must exist, at least one), else on the only
        chain every shared coin (each must exist), else the shared coins this chain has."""
        if chain.key in explicit_by_chain:
            chain_assets = {
                asset.symbol: asset
                for asset in (
                    self.chains_service.get_asset(chain.key, symbol=symbol) for symbol in explicit_by_chain[chain.key]
                )
            }
            if not chain_assets:
                raise ApiRefusalBuilder().build(
                    ApiErrorCode.VALIDATION_ERROR, message=f"assets_by_chain.{chain.key}: tick at least one coin"
                )
            return chain_assets
        if is_only_chain:
            return {
                asset.symbol: asset
                for asset in (self.chains_service.get_asset(chain.key, symbol=symbol) for symbol in asset_symbols)
            }
        return {
            asset.symbol: asset
            for symbol in asset_symbols
            if (asset := self.chain_facts_service.find_asset(chain, symbol=symbol)) is not None
        }

    def list_every_asset_symbol(self, *, chain_keys: list[str]) -> list[str]:
        """Every coin of the chains, each symbol once, in chain order: what an invoice made with no ``assets`` accepts."""
        return list(
            dict.fromkeys(
                asset.symbol for chain_key in chain_keys for asset in self.chains_service.get_chain(chain_key).assets
            )
        )

    def is_monero_chain(self, chain: ChainConfiguration) -> bool:
        match chain:
            case MoneroChainConfiguration():
                return True
            case _:
                return False
