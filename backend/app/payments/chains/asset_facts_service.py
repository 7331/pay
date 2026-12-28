from collections.abc import Iterable, Mapping
from decimal import Decimal

from app.payments.chains.models import AssetConfiguration


class AssetFactsService:
    """An asset's configured amounts in base units, and which balances are worth a sweep."""

    def get_minimum_sweep_base_units(self, asset: AssetConfiguration) -> int:
        return int(asset.minimum_sweep_amount.scaleb(asset.decimals))

    def select_sweepable_balances(
        self, balances_by_symbol: Mapping[str, int | None], *, assets: Iterable[AssetConfiguration]
    ) -> dict[str, int]:
        """The balances worth a sweep: at least their coin's minimum. A coin that could not be read is left out."""
        return {
            asset.symbol: balance
            for asset in assets
            if (balance := balances_by_symbol.get(asset.symbol)) is not None
            and balance >= self.get_minimum_sweep_base_units(asset)
        }

    def convert_to_base_units(self, asset: AssetConfiguration, *, amount: Decimal) -> int:
        """An amount in token units (as chains.toml writes them) in base units."""
        return int(amount.scaleb(asset.decimals))
