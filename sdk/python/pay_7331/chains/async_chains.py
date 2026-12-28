from pay_7331.models import ListedChain, Page
from pay_7331.transport.async_http_transport import AsyncHTTPTransport
from pay_7331.transport.models import APIRequest


class AsyncChains:
    """``pay.chains``: the networks a new invoice can use, and their coins."""

    def __init__(self, transport: AsyncHTTPTransport) -> None:
        self.transport = transport

    async def list(self) -> Page[ListedChain]:
        """Every network at once."""
        return await self.transport.send(APIRequest(method="GET", path=("chains",)), response_model=Page[ListedChain])
