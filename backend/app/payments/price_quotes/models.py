"""Price reads and quotes other domains use.

``GET /api/v1/rates`` (2026-10-21): each enabled coin's price as the invoices are quoted at.

Typed log records of price reads.
"""

from datetime import datetime
from decimal import Decimal
import logging

from pydantic import BaseModel, ConfigDict

from app.shared.logging import LogEvent
from app.shared.models import ApiResponse


class ChainPrices(BaseModel):
    """USD per whole unit of each asset and per euro, as the chain's feeds answered."""

    model_config = ConfigDict(frozen=True)

    chain_key: str
    asset_prices_usd: dict[str, Decimal]
    eur_price_usd: Decimal

    def fiat_price_usd(self, fiat_currency: str) -> Decimal:
        return Decimal(1) if fiat_currency == "USD" else self.eur_price_usd


class QuoteValue(BaseModel):
    model_config = ConfigDict(frozen=True)

    quote_id: int
    asset_symbol: str
    fiat_currency: str
    asset_price_usd: Decimal
    fiat_price_usd: Decimal
    eur_price_usd: Decimal
    fiat_amount: Decimal
    amount_base_units: int
    created_at: datetime
    expires_at: datetime
    superseded_at: datetime | None

    @property
    def asset_price_in_fiat(self) -> Decimal:
        """Fiat units per whole asset unit."""
        return self.asset_price_usd / self.fiat_price_usd

    def is_live_at(self, moment: datetime) -> bool:
        live_until = min(self.expires_at, self.superseded_at) if self.superseded_at else self.expires_at
        return self.created_at <= moment < live_until


class AssetRateResponse(ApiResponse):
    # The chain's key, as in `GET /chains`; the same coin on two chains has a row (and a feed) on each.
    chain: str
    asset: str
    # Decimal strings: USD per whole coin (a pegged stablecoin's 1 within 0.5% of the peg, never above 1 off it) and
    # EUR per whole coin (that over the chain's EUR/USD feed, 8 decimals). Both null while the chain's feeds are stale
    # or unreadable.
    usd: str | None
    eur: str | None


class RateListResponse(ApiResponse):
    rates: list[AssetRateResponse]


class PriceFeedStale(LogEvent):
    level = logging.WARNING
    message = "A Chainlink feed answer is older than the chain allows"
    operation = "price_read"
    chain_key: str
    feed_address: str
    age_seconds: int


class PriceFeedUnreadable(LogEvent):
    level = logging.WARNING
    message = "Chainlink feeds could not be read"
    operation = "price_read"
    chain_key: str


class PriceCacheUnavailable(LogEvent):
    level = logging.WARNING
    message = "The price cache in Redis is unavailable; reading the feeds"
    operation = "price_read"
