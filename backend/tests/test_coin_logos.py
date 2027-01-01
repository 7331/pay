"""A coin's logo: fetched from CoinGecko once, only for listed coins, and never from anywhere else."""

from datetime import timedelta
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from coingecko_mobile_api.client import CoinGeckoClient
from fastapi import HTTPException
import httpx2

from app.payments.chains.coin_logo_service import CoinLogoService, find_image_media_type
from app.payments.chains.enabled_chains import read_switched_off_chains
from app.payments.chains.service import ChainsService


class CoinLogoTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.png_image = b"\x89PNG\r\n\x1a\nlogo"
        self.logo_url = "https://coin-images.coingecko.com/coins/images/1/large/coin.png"
        self.image_response = httpx2.Response(200, content=self.png_image)
        self.requested_urls: list[str] = []
        self.http_client = httpx2.AsyncClient(
            transport=httpx2.MockTransport(self.answer),
            base_url="https://mobile-api.coingecko.com",
            follow_redirects=True,
        )
        self.addAsyncCleanup(self.http_client.aclose)
        # The coin's details, of which only the image matters here.
        self.fetch_coin = AsyncMock()
        self.fetch_coin.return_value.image.large = self.logo_url
        self.enterContext(patch.object(CoinGeckoClient, "fetch_coin", self.fetch_coin))
        self.redis_values: dict[str, bytes] = {}
        redis = AsyncMock()
        redis.get.side_effect = self.redis_values.get
        redis.set.side_effect = self.set_in_redis
        self.service = CoinLogoService(
            chains_service=ChainsService(chains=[], switched_off_chains=read_switched_off_chains()),
            coingecko_client=CoinGeckoClient(self.http_client),
            redis=redis,
        )

    def set_in_redis(self, key: str, value: bytes, *, ex: timedelta, nx: bool = False) -> bool | None:  # noqa: PLR0917
        self.assertGreater(ex, timedelta(0))
        if nx and key in self.redis_values:
            return None
        self.redis_values[key] = value
        return True

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        self.requested_urls.append(str(request.url))
        return self.image_response

    async def check_status(self, coingecko_id: str, *, expected_status: int) -> None:
        with self.assertRaises(HTTPException) as raised:
            await self.service.read_logo(coingecko_id)
        self.assertEqual(raised.exception.status_code, expected_status)

    async def test_a_logo_is_fetched_once_also_for_a_switched_off_network(self) -> None:
        self.assertEqual(await self.service.read_logo("usd-coin"), self.png_image)
        self.assertEqual(await self.service.read_logo("usd-coin"), self.png_image)
        self.assertEqual(self.requested_urls, [self.logo_url])

    async def test_a_coin_that_is_not_listed_is_never_asked_for(self) -> None:
        await self.check_status("dogecoin", expected_status=404)
        self.fetch_coin.assert_not_awaited()

    async def test_a_failed_fetch_is_not_repeated_at_once(self) -> None:
        self.fetch_coin.side_effect = httpx2.ConnectError("down")
        await self.check_status("usd-coin", expected_status=503)
        await self.check_status("usd-coin", expected_status=503)
        self.fetch_coin.assert_awaited_once()

    async def test_an_image_address_outside_coingecko_is_not_opened(self) -> None:
        for image_url in (
            "http://coin-images.coingecko.com/coin.png",
            "https://169.254.169.254/latest/meta-data",
            "https://coingecko.com.example.com/coin.png",
            "https://coin-images.coingecko.com@example.com/coin.png",
            "/api/v1/something",
        ):
            with self.subTest(image_url=image_url):
                self.fetch_coin.return_value.image.large = image_url
                self.assertIsNone(await self.service.download_logo("usd-coin"))
        self.assertEqual(self.requested_urls, [])

    async def test_a_redirect_a_page_and_a_huge_file_are_no_logo(self) -> None:
        for image_response in (
            httpx2.Response(302, headers={"Location": "https://example.com/coin.png"}),
            httpx2.Response(200, content=b"<svg xmlns='http://www.w3.org/2000/svg'/>"),
            httpx2.Response(200, content=self.png_image + bytes(600 * 1024)),
        ):
            with self.subTest(status=image_response.status_code):
                self.image_response = image_response
                self.assertIsNone(await self.service.download_logo("usd-coin"))
        self.assertEqual(set(self.requested_urls), {self.logo_url})

    def test_the_bytes_say_which_image_it_is(self) -> None:
        self.assertEqual(find_image_media_type(self.png_image), "image/png")
        self.assertEqual(find_image_media_type(b"\xff\xd8\xff\xe0"), "image/jpeg")
        self.assertEqual(find_image_media_type(b"RIFF\x00\x00\x00\x00WEBPVP8 "), "image/webp")
        self.assertIsNone(find_image_media_type(b"<html>"))
