from collections.abc import AsyncIterator
from contextlib import aclosing

import httpx

from pay_7331.transport.api_protocol import ApiProtocol, ResponseType
from pay_7331.transport.models import ApiRequest


class AsyncHttpTransport:
    """``HttpTransport`` over ``httpx.AsyncClient``."""

    def __init__(self, api_protocol: ApiProtocol, *, http_client: httpx.AsyncClient) -> None:
        self.api_protocol = api_protocol
        self.http_client = http_client

    async def send(self, api_request: ApiRequest, *, response_model: type[ResponseType]) -> ResponseType:
        http_request = self.api_protocol.build_http_request(api_request, http_client=self.http_client)
        try:
            # Whatever a caller's own client is set to: the bearer token signs the request, and a redirect is an error.
            response = await self.http_client.send(http_request, auth=None, follow_redirects=False)
        except httpx.RequestError as error:
            transport_error = self.api_protocol.build_transport_error(error, http_request=http_request)
        else:
            return self.api_protocol.read_response(response, response_model=response_model)
        raise transport_error

    async def stream_csv(self, api_request: ApiRequest) -> AsyncIterator[bytes]:
        http_request = self.api_protocol.build_http_request(api_request, http_client=self.http_client)
        try:
            async with aclosing(
                await self.http_client.send(http_request, stream=True, auth=None, follow_redirects=False)
            ) as response:
                if not response.is_success:
                    await response.aread()
                    raise self.api_protocol.build_api_error(response)
                self.api_protocol.require_csv(response)
                async for chunk in response.aiter_bytes():
                    yield chunk
                return
        except httpx.RequestError as error:
            transport_error = self.api_protocol.build_transport_error(error, http_request=http_request)
        raise transport_error
