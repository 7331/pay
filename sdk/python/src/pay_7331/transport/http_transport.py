from collections.abc import Iterator
from contextlib import closing

import httpx

from pay_7331.transport.api_protocol import ApiProtocol, ResponseType
from pay_7331.transport.models import ApiRequest


class HttpTransport:
    """Sends requests over ``httpx.Client`` and blocks until the answer is in."""

    def __init__(self, api_protocol: ApiProtocol, *, http_client: httpx.Client) -> None:
        self.api_protocol = api_protocol
        self.http_client = http_client

    def send(self, api_request: ApiRequest, *, response_model: type[ResponseType]) -> ResponseType:
        http_request = self.api_protocol.build_http_request(api_request, http_client=self.http_client)
        try:
            # Whatever a caller's own client is set to: the bearer token signs the request, and a redirect is an error.
            response = self.http_client.send(http_request, auth=None, follow_redirects=False)
        except httpx.RequestError as error:
            transport_error = self.api_protocol.build_transport_error(error, http_request=http_request)
        else:
            return self.api_protocol.read_response(response, response_model=response_model)
        raise transport_error

    def stream_csv(self, api_request: ApiRequest) -> Iterator[bytes]:
        http_request = self.api_protocol.build_http_request(api_request, http_client=self.http_client)
        try:
            with closing(
                self.http_client.send(http_request, stream=True, auth=None, follow_redirects=False)
            ) as response:
                if not response.is_success:
                    response.read()
                    raise self.api_protocol.build_api_error(response)
                self.api_protocol.require_csv(response)
                yield from response.iter_bytes()
                return
        except httpx.RequestError as error:
            transport_error = self.api_protocol.build_transport_error(error, http_request=http_request)
        raise transport_error
