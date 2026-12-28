from decimal import Decimal

from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.chain_presenter import ChainPresenter
from app.payments.chains.models import ChainConfiguration
from app.payments.invoices.models import PaymentOption
from app.payments.price_quotes.models import ChainPrices
from app.payments.price_quotes.quote_facts_service import QuoteFactsService
from app.shared.base_unit_converter import BaseUnitConverter
from app.shared.decimal_amount_formatter import DecimalAmountFormatter


class PaymentOptionPresenter:
    """The coins an invoice or a quantity link offers across chains, each with its estimate."""

    def __init__(self) -> None:
        self.chain_facts_service = ChainFactsService()
        self.chain_presenter = ChainPresenter()
        self.quote_facts_service = QuoteFactsService()
        self.base_unit_converter = BaseUnitConverter()
        self.decimal_amount_formatter = DecimalAmountFormatter()

    def present_payment_options(
        self,
        chains_by_key: dict[str, ChainConfiguration],
        *,
        offered_assets_by_chain: dict[str, list[str]],
        prices_by_chain: dict[str, ChainPrices],
        fiat_amount: Decimal,
        fiat_currency: str,
    ) -> list[PaymentOption]:
        """One option per offered coin of each chain, in the maker's order. ``prices_by_chain`` lacks a chain whose prices
        could not be read: its options have no amount."""
        options: list[PaymentOption] = []
        for chain_key, asset_symbols in offered_assets_by_chain.items():
            chain = chains_by_key[chain_key]
            chain_prices = prices_by_chain.get(chain_key)
            amount_text_by_symbol = (
                self.estimate_fiat_amount_by_asset_symbol(
                    fiat_amount,
                    fiat_currency=fiat_currency,
                    asset_symbols=asset_symbols,
                    chain=chain,
                    prices=chain_prices,
                )
                if chain_prices is not None
                else {}
            )
            for asset_symbol in asset_symbols:
                asset = self.chain_facts_service.find_asset(chain, symbol=asset_symbol)
                if asset is None:
                    continue
                options.append(
                    PaymentOption(
                        chain=self.chain_presenter.present_chain(chain),
                        asset=self.chain_presenter.present_asset(asset),
                        amount=amount_text_by_symbol.get(asset.symbol),
                    )
                )
        return options

    def estimate_fiat_amount_by_asset_symbol(
        self,
        fiat_amount: Decimal,
        *,
        fiat_currency: str,
        asset_symbols: list[str],
        chain: ChainConfiguration,
        prices: ChainPrices,
    ) -> dict[str, str]:
        """Each priced asset's amount for ``fiat_amount`` at the live feed price, rounded as a quote is, as the API's
        decimal text."""
        fiat_price_usd = self.quote_facts_service.get_fiat_price_usd(prices, fiat_currency=fiat_currency)
        amount_text_by_symbol: dict[str, str] = {}
        for asset_symbol in asset_symbols:
            asset = self.chain_facts_service.find_asset(chain, symbol=asset_symbol)
            price_usd = prices.asset_prices_usd.get(asset_symbol)
            if asset is None or price_usd is None or price_usd <= 0:
                continue
            amount_base_units = self.base_unit_converter.ceil_to_base_units(
                fiat_amount * fiat_price_usd / price_usd,
                decimals=asset.decimals,
                quote_decimals=asset.quote_decimals,
            )
            amount_text_by_symbol[asset_symbol] = self.decimal_amount_formatter.format_base_units(
                amount_base_units, decimals=asset.decimals
            )
        return amount_text_by_symbol
