"""Price reads and quotes other domains use.

``GET /api/v1/rates`` (2026-10-21): each enabled coin's price as the invoices are quoted at.
"""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from app.shared.models import APIResponse


class ChainPrices(BaseModel):
    """USD per whole unit of each asset and per euro, as the chain's feeds answered."""

    model_config = ConfigDict(frozen=True)

    chain_key: str
    asset_prices_usd: dict[str, Decimal]
    eur_price_usd: Decimal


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


class AssetRateResponse(APIResponse):
    # The same coin on two chains has a row (and a feed) on each.
    chain_id: str
    asset_symbol: str
    # Decimal strings: USD per whole coin (a pegged stablecoin's 1 within 0.5% of the peg, never above 1 off it) and
    # EUR per whole coin (that over the chain's EUR/USD feed, 8 decimals). Both null while the chain's feeds are stale
    # or unreadable.
    usd: str | None
    eur: str | None


class RateListResponse(APIResponse):
    """Every rate at once: ``next_cursor`` is always null."""

    items: list[AssetRateResponse]
    next_cursor: str | None
