from datetime import datetime
from decimal import Decimal

from app.payments.price_quotes.models import ChainPrices, QuoteValue


class QuoteFactsService:
    """Answers what a chain's prices and a quote imply: the fiat currency's price, the asset's price in fiat, and
    whether the quote is live at a moment."""

    def get_fiat_price_usd(self, prices: ChainPrices, *, fiat_currency: str) -> Decimal:
        match fiat_currency:
            case "USD":
                return Decimal(1)
            case "EUR":
                return prices.eur_price_usd
            case _:
                raise ValueError(f"no price for the fiat currency {fiat_currency!r}")

    def get_asset_price_in_fiat(self, quote: QuoteValue) -> Decimal:
        """Fiat units per whole asset unit."""
        return quote.asset_price_usd / quote.fiat_price_usd

    def is_live_at(self, quote: QuoteValue, *, moment: datetime) -> bool:
        live_until = min(quote.expires_at, quote.superseded_at) if quote.superseded_at else quote.expires_at
        return quote.created_at <= moment < live_until
