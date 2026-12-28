from decimal import Decimal

from app.payments.chains.models import AssetConfiguration


class AssetFactsService:
    """Answers what an asset's configuration implies: whether it is the native coin, and its amounts in base units."""

    def is_native(self, asset: AssetConfiguration) -> bool:
        return asset.token_address is None

    def get_minimum_sweep_base_units(self, asset: AssetConfiguration) -> int:
        return self.convert_to_base_units(asset, amount=asset.minimum_sweep_amount)

    def convert_to_base_units(self, asset: AssetConfiguration, *, amount: Decimal) -> int:
        """An amount in token units (as chains.toml writes them) in base units."""
        return int(amount.scaleb(asset.decimals))
