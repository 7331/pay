"""Prices from Chainlink and the quotes made from them. A price that is too old on every
node is rejected, and so is any price on a rollup while its sequencer is down or back for less than an hour. An invoice
has one live quote at a time, with the amount rounded up."""

from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from http import HTTPStatus

from fastapi import HTTPException
import httpx
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.infrastructure.chainlink_api.client import ChainlinkAPIClient
from app.infrastructure.redis.client import build_redis_key
from app.payments.chains.chain_facts_service import ChainFactsService
from app.payments.chains.models import AssetConfiguration, ChainConfiguration
from app.payments.chains.service import ChainsService
from app.payments.price_quotes.models import (
    AssetRateResponse,
    ChainPrices,
    QuoteValue,
    RateListResponse,
)
from app.payments.price_quotes.repository import PriceQuoteRepository
from app.payments.price_quotes.tables import PriceQuote
from app.shared.base_unit_converter import BaseUnitConverter
from app.shared.decimal_amount_formatter import DecimalAmountFormatter
from app.shared.enums import RequestErrorCode

logger = structlog.get_logger(__name__)

# A short-lived copy of each chain's prices in Redis, so polling pages do not read the feeds on every request. Polygon's
# feeds update every half minute or so (chains.toml), so about 30 s is fresh enough.
PRICE_CACHE_SECONDS = 30
# A read that found no fresh price on any endpoint is not tried again for this long, so invoice pages polling through
# a stalled feed cost one read per chain, not one per endpoint per request (2026-10-14).
PRICE_UNAVAILABLE_CACHE_SECONDS = 10

# EUR per coin is a quotient: 8 decimals, as Chainlink's USD feeds answer.
EUR_RATE_QUANTUM = Decimal("0.00000001")

# How far a pegged stablecoin's feed may sit from 1 USD and still count as exactly 1 USD.
USD_PEG_TOLERANCE = Decimal("0.005")


def get_fiat_price_usd(prices: ChainPrices, *, fiat_currency: str) -> Decimal:
    match fiat_currency:
        case "USD":
            return Decimal(1)
        case "EUR":
            return prices.eur_price_usd
        case _:
            raise ValueError(f"no price for the fiat currency {fiat_currency!r}")


def get_asset_price_in_fiat(quote: QuoteValue) -> Decimal:
    """Fiat units per whole asset unit."""
    return quote.asset_price_usd / quote.fiat_price_usd


def is_quote_live_at(quote: QuoteValue, *, moment: datetime) -> bool:
    live_until = min(quote.expires_at, quote.superseded_at) if quote.superseded_at is not None else quote.expires_at
    return quote.created_at <= moment < live_until


class PriceQuoteService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        redis: Redis,
        chains_service: ChainsService,
        chainlink_clients: dict[str, ChainlinkAPIClient],
    ) -> None:
        self.repository = PriceQuoteRepository(session=session)
        self.redis = redis
        self.chains_service = chains_service
        self.chainlink_clients = chainlink_clients

    def present_quote(self, quote: PriceQuote) -> QuoteValue:
        return QuoteValue(
            asset_price_usd=quote.asset_price_usd,
            fiat_price_usd=quote.fiat_price_usd,
            eur_price_usd=quote.eur_price_usd,
            amount_base_units=quote.amount_base_units,
            created_at=quote.created_at,
            expires_at=quote.expires_at,
            superseded_at=quote.superseded_at,
        )

    def get_pegged_price_usd(self, asset: AssetConfiguration, *, feed_price_usd: Decimal) -> Decimal:
        """A pegged stablecoin is worth exactly 1 USD while its feed is within ``USD_PEG_TOLERANCE`` of the peg, so a
        5 USD invoice asks 5.00 USDC; off the peg it is worth the feed price but never above 1 USD, so a
        depeg below asks more coins and a feed above the peg never asks fewer than the fiat amount."""
        if not asset.usd_peg:
            return feed_price_usd
        if abs(feed_price_usd - 1) <= USD_PEG_TOLERANCE:
            return Decimal(1)
        return min(feed_price_usd, Decimal(1))

    def build_chain_prices_key(self, chain_key: str) -> str:
        return build_redis_key("prices", "v2", "chain", chain_key)

    def build_unavailable_key(self, chain_key: str) -> str:
        return build_redis_key("prices", "v1", "unavailable", chain_key)

    async def find_cached_chain_prices(self, chain_key: str) -> ChainPrices | None:
        cached = await self.redis.get(self.build_chain_prices_key(chain_key))
        return ChainPrices.model_validate_json(cached) if cached is not None else None

    async def write_to_price_cache(self, key: str, *, value: str, lifetime_seconds: int) -> None:
        try:
            await self.redis.set(key, value, ex=lifetime_seconds)
        except RedisError:
            logger.warning("The price cache in Redis is unavailable; the feeds' answer is not kept")

    async def read_chain_prices(self, chain_key: str) -> ChainPrices:
        """``find_chain_prices``, or 503 ``price_unavailable`` when there are none."""
        if (prices := await self.find_chain_prices(chain_key)) is None:
            raise HTTPException(status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail=RequestErrorCode.PRICE_UNAVAILABLE)
        return prices

    async def find_chain_prices(self, chain_key: str) -> ChainPrices | None:
        """Every configured asset's USD price and EUR/USD, from Redis when a copy is fresh, else from the feeds. None
        when the feeds do not answer (stale, sequencer down, unreachable); the reads right after are answered from a
        short Redis mark instead."""
        chain = self.chains_service.get_chain(chain_key)
        try:
            cached = await self.find_cached_chain_prices(chain_key)
            marked_unavailable = cached is None and bool(await self.redis.exists(self.build_unavailable_key(chain_key)))
        except RedisError:
            logger.warning("The price cache in Redis is unavailable; reading the feeds")
            cached = None
            marked_unavailable = False
        # A copy written before an asset was added to chains.toml lacks it: read the feeds instead (2026-10-11).
        if cached is not None and all(asset.symbol in cached.asset_prices_usd for asset in chain.assets):
            return cached
        if marked_unavailable:
            return None
        if (prices := await self.read_feeds(chain)) is None:
            await self.write_to_price_cache(
                self.build_unavailable_key(chain_key), value="1", lifetime_seconds=PRICE_UNAVAILABLE_CACHE_SECONDS
            )
            return None
        await self.write_to_price_cache(
            self.build_chain_prices_key(chain_key), value=prices.model_dump_json(), lifetime_seconds=PRICE_CACHE_SECONDS
        )
        return prices

    async def read_feeds(self, chain: ChainConfiguration) -> ChainPrices | None:
        """None when no node gives a price of every feed within its age limit."""
        # Each asset feed's own limit (XMR/USD is a 24 h feed), EUR/USD the chain's.
        feeds = [
            *((asset.usd_feed, asset.maximum_price_age_seconds) for asset in chain.assets),
            (chain.eur_usd_feed, chain.maximum_price_age_seconds),
        ]
        try:
            # A stale answer moves the read to the next endpoint first, so one endpoint lagging behind the tip stops
            # no price; a reading still stale below is stale on every endpoint that answered (2026-10-13).
            readings = await self.chainlink_clients[chain.key].read_feeds(
                feeds, sequencer_uptime_feed=chain.sequencer_uptime_feed
            )
        except httpx.HTTPError:
            logger.warning("Chainlink feeds could not be read", chain_key=chain.key)
            return None
        now_timestamp = int(datetime.now(UTC).timestamp())
        for reading, (_, maximum_age_seconds) in zip(readings, feeds, strict=True):
            if (age_seconds := now_timestamp - reading.updated_at_timestamp) > maximum_age_seconds:
                logger.warning(
                    "A Chainlink feed answer is older than the chain allows",
                    chain_key=chain.key,
                    feed_address=reading.feed_address,
                    age_seconds=age_seconds,
                )
                return None
        return ChainPrices(
            asset_prices_usd={
                asset.symbol: self.get_pegged_price_usd(asset, feed_price_usd=reading.price)
                for asset, reading in zip(chain.assets, readings[:-1], strict=True)
            },
            eur_price_usd=readings[-1].price,
        )

    async def list_exchange_rates(self) -> RateListResponse:
        """``GET /rates``: each coin of each chain that takes invoices at the price a quote would use now; a chain
        whose feeds do not answer lists its coins with null prices, and the other chains are unaffected."""
        rates: list[AssetRateResponse] = []
        for chain in self.chains_service.chains:
            if not ChainFactsService().takes_invoices(chain):
                continue
            if (prices := await self.find_chain_prices(chain.key)) is None:
                rates.extend(
                    AssetRateResponse(chain_id=chain.key, asset_symbol=asset.symbol, usd=None, eur=None)
                    for asset in chain.assets
                )
                continue
            for asset in chain.assets:
                price_usd = prices.asset_prices_usd[asset.symbol]
                price_eur = (price_usd / prices.eur_price_usd).quantize(EUR_RATE_QUANTUM, rounding=ROUND_HALF_EVEN)
                rates.append(
                    AssetRateResponse(
                        chain_id=chain.key,
                        asset_symbol=asset.symbol,
                        usd=DecimalAmountFormatter().format_decimal_text(price_usd),
                        eur=DecimalAmountFormatter().format_decimal_text(price_eur),
                    )
                )
        return RateListResponse(items=rates, next_cursor=None)

    async def create_quote(
        self,
        invoice_id: str,
        *,
        chain_key: str,
        asset: AssetConfiguration,
        fiat_currency: str,
        fiat_amount: Decimal,
        lifetime_seconds: int,
    ) -> QuoteValue:
        """Supersede the invoice's live quote and make a new one for ``fiat_amount``, live for the lifetime."""
        prices = await self.read_chain_prices(chain_key)
        asset_price_usd = prices.asset_prices_usd[asset.symbol]
        fiat_price_usd = get_fiat_price_usd(prices, fiat_currency=fiat_currency)
        now = datetime.now(UTC)
        await self.repository.supersede_live_quotes(invoice_id, superseded_at=now)
        quote = await self.repository.insert_quote(
            PriceQuote(
                invoice_id=invoice_id,
                chain_key=chain_key,
                asset_symbol=asset.symbol,
                fiat_currency=fiat_currency,
                asset_price_usd=asset_price_usd,
                fiat_price_usd=fiat_price_usd,
                eur_price_usd=prices.eur_price_usd,
                fiat_amount=fiat_amount,
                amount_base_units=BaseUnitConverter().ceil_to_base_units(
                    fiat_amount * fiat_price_usd / asset_price_usd,
                    decimals=asset.decimals,
                    quote_decimals=asset.quote_decimals,
                ),
                created_at=now,
                expires_at=now + timedelta(seconds=lifetime_seconds),
            )
        )
        return self.present_quote(quote)

    async def list_quotes(self, invoice_id: str) -> list[QuoteValue]:
        return [self.present_quote(quote) for quote in await self.repository.list_quotes_for_invoice(invoice_id)]

    async def list_quotes_by_invoice(self, invoice_ids: list[str]) -> dict[str, list[QuoteValue]]:
        """Every quote of each invoice, oldest first, in one read (the CSV export)."""
        quotes_by_invoice: dict[str, list[QuoteValue]] = {invoice_id: [] for invoice_id in invoice_ids}
        for quote in await self.repository.list_quotes_for_invoices(invoice_ids):
            quotes_by_invoice[quote.invoice_id].append(self.present_quote(quote))
        return quotes_by_invoice

    async def find_latest_quote(self, invoice_id: str) -> QuoteValue | None:
        quote = await self.repository.find_latest_quote(invoice_id)
        return self.present_quote(quote) if quote is not None else None
