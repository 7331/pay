from collections.abc import AsyncIterator
from contextlib import aclosing

import httpx

from pay_7331.transport.api_protocol import APIProtocol, ResponseType
from pay_7331.transport.models import APIRequest


class AsyncHTTPTransport:
    """``HTTPTransport`` over ``httpx.AsyncClient``."""

    def __init__(self, api_protocol: APIProtocol, *, http_client: httpx.AsyncClient) -> None:
        self.api_protocol = api_protocol
        self.http_client = http_client

    async def send(self, api_request: APIRequest, *, response_model: type[ResponseType]) -> ResponseType:
        response = await self.send_request(api_request, stream=False)
        return self.api_protocol.read_response(response, response_model=response_model)

    async def stream_csv(self, api_request: APIRequest) -> AsyncIterator[bytes]:
        try:
            async with aclosing(await self.send_request(api_request, stream=True)) as response:
                if not response.is_success:
                    await response.aread()
                    self.api_protocol.raise_for_status(response)
                self.api_protocol.require_csv(response)
                async for chunk in response.aiter_bytes():
                    yield chunk
                return
        except httpx.RequestError as error:
            connection_error = self.api_protocol.detach_connection_error(error)
        raise connection_error

    async def send_request(self, api_request: APIRequest, *, stream: bool) -> httpx.Response:
        """The answer. Once sent, the request loses its token: every httpx error and response keeps the request."""
        http_request = self.api_protocol.build_http_request(api_request, http_client=self.http_client)
        try:
            # Whatever a caller's own client is set to: the bearer token signs the request, and a redirect is an error.
            return await self.http_client.send(http_request, stream=stream, auth=None, follow_redirects=False)
        except httpx.RequestError as error:
            connection_error = self.api_protocol.detach_connection_error(error)
        finally:
            http_request.headers.pop("Authorization", None)
        raise connection_error
