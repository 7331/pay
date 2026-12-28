from collections.abc import Sequence

from app.payments.chains.models import EVMChainConfiguration
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class HoldingsDescriber:
    """What an address holds as text, coin by coin in the chain's order ("1.5 USDC, 2 POL")."""

    def describe_holdings(self, chain: EVMChainConfiguration, *, held_by_symbol: dict[str, int]) -> str:
        parts: Sequence[str] = [
            f"{DecimalAmountFormatter().format_base_units(amount, decimals=asset.decimals)} {asset.symbol}"
            for asset in chain.assets
            if (amount := held_by_symbol.get(asset.symbol))
        ]
        return ", ".join(parts)
