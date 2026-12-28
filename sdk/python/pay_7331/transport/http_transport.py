from collections.abc import Iterator
from contextlib import closing

import httpx

from pay_7331.transport.api_protocol import APIProtocol, ResponseType
from pay_7331.transport.models import APIRequest


class HTTPTransport:
    """Sends requests over ``httpx.Client`` and blocks until the answer is in."""

    def __init__(self, api_protocol: APIProtocol, *, http_client: httpx.Client) -> None:
        self.api_protocol = api_protocol
        self.http_client = http_client

    def send(self, api_request: APIRequest, *, response_model: type[ResponseType]) -> ResponseType:
        response = self.send_request(api_request, stream=False)
        return self.api_protocol.read_response(response, response_model=response_model)

    def stream_csv(self, api_request: APIRequest) -> Iterator[bytes]:
        try:
            with closing(self.send_request(api_request, stream=True)) as response:
                if not response.is_success:
                    response.read()
                    self.api_protocol.raise_for_status(response)
                self.api_protocol.require_csv(response)
                yield from response.iter_bytes()
                return
        except httpx.RequestError as error:
            connection_error = self.api_protocol.detach_connection_error(error)
        raise connection_error

    def send_request(self, api_request: APIRequest, *, stream: bool) -> httpx.Response:
        """The answer. Once sent, the request loses its token: every httpx error and response keeps the request."""
        http_request = self.api_protocol.build_http_request(api_request, http_client=self.http_client)
        try:
            # Whatever a caller's own client is set to: the bearer token signs the request, and a redirect is an error.
            return self.http_client.send(http_request, stream=stream, auth=None, follow_redirects=False)
        except httpx.RequestError as error:
            connection_error = self.api_protocol.detach_connection_error(error)
        finally:
            http_request.headers.pop("Authorization", None)
        raise connection_error
