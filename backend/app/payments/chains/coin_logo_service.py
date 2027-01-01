from datetime import timedelta
from http import HTTPStatus

from coingecko_mobile_api.client import CoinGeckoClient
from fastapi import HTTPException
import httpx2
from pydantic import ValidationError
from redis.asyncio import Redis
import structlog

from app.infrastructure.redis.client import build_redis_key
from app.payments.chains.enums import ChainErrorCode
from app.payments.chains.service import ChainsService
from app.shared.enums import RequestErrorCode

logger = structlog.get_logger(__name__)


def find_image_media_type(content: bytes) -> str | None:
    """By the first bytes, since CoinGecko's file names and headers call some WebP and JPEG files PNG. SVG is not among
    them: it can hold a script."""
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    return None


class CoinLogoService:
    """The logos of the coins in backend/chains.toml, fetched from CoinGecko on first use and kept in Redis. Payers'
    browsers only ever ask this gateway for them."""

    def __init__(self, *, chains_service: ChainsService, coingecko_client: CoinGeckoClient, redis: Redis) -> None:
        self.coingecko_ids = chains_service.list_coingecko_ids()
        self.coingecko_client = coingecko_client
        self.redis = redis

    async def read_logo(self, coingecko_id: str) -> bytes:
        """Only a listed coin's, so nobody can fetch anything else through here."""
        if coingecko_id not in self.coingecko_ids:
            raise HTTPException(status_code=HTTPStatus.NOT_FOUND, detail=ChainErrorCode.COIN_LOGO_NOT_FOUND)
        logo_key = build_redis_key("coin_logo", "v1", "image", coingecko_id)
        match await self.redis.get(logo_key):
            case bytes() as saved_logo:
                return saved_logo
        # One attempt in 5 minutes, by one request of one worker: a CoinGecko that is down is left alone, and whoever
        # asks meanwhile sees the coin's initials.
        attempt_key = build_redis_key("coin_logo", "v1", "attempt", coingecko_id)
        may_ask = await self.redis.set(attempt_key, b"1", nx=True, ex=timedelta(minutes=5))
        if not may_ask or (logo := await self.download_logo(coingecko_id)) is None:
            raise HTTPException(status_code=HTTPStatus.SERVICE_UNAVAILABLE, detail=RequestErrorCode.SERVICE_UNAVAILABLE)
        await self.redis.set(logo_key, logo, ex=timedelta(days=30))
        return logo

    async def download_logo(self, coingecko_id: str) -> bytes | None:
        try:
            coin = await self.coingecko_client.fetch_coin(
                coin_id=coingecko_id,
                localization=False,
                tickers=False,
                market_data=False,
                community_data=False,
                developer_data=False,
            )
            logo = await self.download_image(coin.image.large)
        except (httpx2.HTTPError, httpx2.InvalidURL, ValidationError) as error:
            logger.warning("CoinGecko did not give a coin's logo", coingecko_id=coingecko_id, error=repr(error)[:300])
            return None
        if logo is None or find_image_media_type(logo) is None:
            logger.warning("CoinGecko's logo of a coin is not an image we serve", coingecko_id=coingecko_id)
            return None
        return logo

    async def download_image(self, image_url: str) -> bytes | None:
        """None for an address outside CoinGecko or a file above 512 KB. The address comes from their reply, so it is not
        followed anywhere else, by a redirect either."""
        url = httpx2.URL(image_url)
        if url.scheme != "https" or not url.host.endswith(".coingecko.com"):
            return None
        content = b""
        async with self.coingecko_client.http_client.stream(
            "GET", url, headers={"Accept": "image/png, image/jpeg, image/webp"}, follow_redirects=False
        ) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                content += chunk
                if len(content) > 512 * 1024:
                    return None
        return content
