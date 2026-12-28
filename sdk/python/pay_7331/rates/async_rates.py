from pay_7331.models import Page, Rate
from pay_7331.transport.async_http_transport import AsyncHTTPTransport
from pay_7331.transport.models import APIRequest


class AsyncRates:
    """``pay.rates``: what each coin is worth in USD and EUR now."""

    def __init__(self, transport: AsyncHTTPTransport) -> None:
        self.transport = transport

    async def list(self) -> Page[Rate]:
        """Every coin on every network at once."""
        return await self.transport.send(APIRequest(method="GET", path=("rates",)), response_model=Page[Rate])
