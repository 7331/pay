"""JSON-RPC 2.0 requests over httpx, single and batched (https://www.jsonrpc.org/specification)."""

import asyncio
from collections.abc import Sequence
from itertools import count
import ssl

import httpx
from pydantic import JsonValue
from pydantic_core import from_json, to_json

# The whole exchange, connecting and the reply's body included; httpx bounds each step of it by the same.
REQUEST_TIMEOUT_SECONDS = 30.0
# One connection per request: a public endpoint closes idle ones at times of its own, and a request sent on a
# connection being closed fails.
CONNECTION_LIMITS = httpx.Limits(max_connections=100, max_keepalive_connections=0)
# httpx raises once it has followed more than this, so the tenth redirect fails.
MAXIMUM_REDIRECTS = 9
REQUEST_HEADERS = {
    "Connection": "close",
    "Content-Type": "application/json",
    # The name these requests have always gone out under: a public endpoint may filter or limit by it.
    "User-Agent": "web3.py/8.0.0/web3.providers.rpc.async_rpc.AsyncHTTPProvider",
}


class JsonRpcTransport:
    """Sends one endpoint's requests and decodes the replies, which it does not judge. Request ids count up from 0 over
    the transport's life, single and batched requests alike. An HTTP status of 400 or above raises
    ``httpx.HTTPStatusError`` with the headers and without reading the body; nothing is retried."""

    def __init__(self, rpc_url: str) -> None:
        self.rpc_url = rpc_url
        self.request_ids = count()
        # The operating system's certificate authorities, and no proxy or .netrc taken from the environment.
        self.http_client = httpx.AsyncClient(
            timeout=REQUEST_TIMEOUT_SECONDS,
            limits=CONNECTION_LIMITS,
            follow_redirects=True,
            max_redirects=MAXIMUM_REDIRECTS,
            trust_env=False,
            verify=ssl.create_default_context(),
        )

    async def send_request(self, method: str, *, parameters: list[JsonValue]) -> object:
        return await self.post(self.build_request(method, parameters=parameters))

    def build_batch(self, method: str, *, parameter_lists: Sequence[list[JsonValue]]) -> list[dict[str, JsonValue]]:
        """One batch of the same method, each request with an ``id`` of its own to match its reply by."""
        return [self.build_request(method, parameters=parameters) for parameters in parameter_lists]

    async def send_batch(self, requests: Sequence[dict[str, JsonValue]]) -> object:
        """The reply comes back as the endpoint ordered it."""
        return await self.post(list(requests))

    def build_request(self, method: str, *, parameters: list[JsonValue]) -> dict[str, JsonValue]:
        return {"id": next(self.request_ids), "jsonrpc": "2.0", "method": method, "params": parameters}

    async def post(self, payload: JsonValue) -> object:
        async with (
            asyncio.timeout(REQUEST_TIMEOUT_SECONDS),
            self.http_client.stream(
                "POST", self.rpc_url, content=to_json(payload), headers=REQUEST_HEADERS
            ) as response,
        ):
            if response.status_code >= httpx.codes.BAD_REQUEST:
                response.raise_for_status()
            return from_json(await response.aread())

    async def close(self) -> None:
        await self.http_client.aclose()
