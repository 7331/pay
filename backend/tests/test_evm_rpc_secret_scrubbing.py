"""Proves an API key carried in an EVM RPC URL never escapes on an exception's message, request, response, or cause."""

import unittest

import httpx2

from app.infrastructure.evm_rpc_api.client import EVMRPCClient
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from tests.rpc_replies import answer_chain_id


def collect_exception_strings(root: BaseException) -> list[str]:
    """Walk the full exception graph (messages, args, causes, contexts, attributes) and collect every string."""
    texts: list[str] = []
    seen_ids: set[int] = set()
    pending: list[object] = [root]
    while pending:
        current = pending.pop()
        if (object_id := id(current)) in seen_ids:
            continue
        seen_ids.add(object_id)
        match current:
            case str():
                texts.append(current)
            case bytes():
                texts.append(current.decode("utf-8", errors="replace"))
            case BaseException():
                texts.append(str(current))
                texts.append(repr(current))
                pending.extend(current.args)
                if current.__cause__ is not None:
                    pending.append(current.__cause__)
                if current.__context__ is not None:
                    pending.append(current.__context__)
                pending.extend(vars(current).values())
            case dict():
                pending.extend(current.keys())
                pending.extend(current.values())
            case list() | tuple() | set() | frozenset():
                pending.extend(current)
            case httpx2.Request() | httpx2.Response() | httpx2.URL():
                texts.append(str(current))
                texts.append(repr(current))
                pending.extend(vars(current).values())
            case _:
                texts.append(repr(current))
    return texts


class TestEVMRPCSecretScrubbing(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.path_marker = "rpc-path-credential-98765"
        self.query_marker = "rpc-query-credential-54321"
        self.keyed_rpc_url = f"https://rpc.example.com/v2/{self.path_marker}?apiKey={self.query_marker}"

    def assert_secrets_absent(self, error: BaseException) -> None:
        combined = "\n".join(collect_exception_strings(error))
        self.assertNotIn(self.path_marker, combined)
        self.assertNotIn(self.query_marker, combined)

    async def test_connect_error_never_leaks_rpc_url(self) -> None:
        def raise_connect_error(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError(f"failed connecting to {request.url}", request=request)

        endpoint = EVMRPCEndpoint(
            self.keyed_rpc_url,
            chain_id=137,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(raise_connect_error)),
        )
        try:
            with self.assertRaises(httpx2.TransportError) as raised:
                await endpoint.read_chain_id()
            self.assert_secrets_absent(raised.exception)
            self.assertIsNone(raised.exception.__cause__)
            self.assertIsNone(raised.exception.__context__)
        finally:
            await endpoint.close()

    async def test_timeout_error_never_leaks_rpc_url(self) -> None:
        def raise_timeout(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ReadTimeout(f"timed out at {request.url}", request=request)

        endpoint = EVMRPCEndpoint(
            self.keyed_rpc_url,
            chain_id=137,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(raise_timeout)),
        )
        try:
            with self.assertRaises(httpx2.ReadTimeout) as raised:
                await endpoint.read_chain_id()
            self.assert_secrets_absent(raised.exception)
        finally:
            await endpoint.close()

    async def test_http_status_and_bad_json_never_leak_rpc_url(self) -> None:
        def return_500_with_url(_request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(500, text=f"upstream failed for {self.keyed_rpc_url}")

        endpoint = EVMRPCEndpoint(
            self.keyed_rpc_url,
            chain_id=137,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(return_500_with_url)),
        )
        try:
            with self.assertRaises(httpx2.RemoteProtocolError) as raised:
                await endpoint.read_chain_id()
            self.assert_secrets_absent(raised.exception)
        finally:
            await endpoint.close()

        def return_html_200(_request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, text=f"<html>bad gateway for {self.keyed_rpc_url}</html>")

        endpoint = EVMRPCEndpoint(
            self.keyed_rpc_url,
            chain_id=137,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(return_html_200)),
        )
        try:
            with self.assertRaises(httpx2.DecodingError) as raised:
                await endpoint.read_chain_id()
            self.assert_secrets_absent(raised.exception)
        finally:
            await endpoint.close()

    async def test_read_logs_transport_and_status_errors_never_leak_rpc_url(self) -> None:
        def raise_connect_error(request: httpx2.Request) -> httpx2.Response:
            if (chain_id_reply := answer_chain_id(request, chain_id=137)) is not None:
                return chain_id_reply
            raise httpx2.ConnectError(f"failed connecting to {request.url}", request=request)

        endpoint = EVMRPCEndpoint(
            self.keyed_rpc_url,
            chain_id=137,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(raise_connect_error)),
        )
        try:
            with self.assertRaises(httpx2.TransportError) as raised:
                await endpoint.read_logs(addresses=[], topics=[], from_block=1, to_block=10)
            self.assert_secrets_absent(raised.exception)
        finally:
            await endpoint.close()

        def return_502(request: httpx2.Request) -> httpx2.Response:
            if (chain_id_reply := answer_chain_id(request, chain_id=137)) is not None:
                return chain_id_reply
            return httpx2.Response(502, text=f"bad gateway {self.keyed_rpc_url}")

        endpoint = EVMRPCEndpoint(
            self.keyed_rpc_url, chain_id=137, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(return_502))
        )
        try:
            with self.assertRaises(httpx2.TransportError) as raised:
                await endpoint.read_logs(addresses=[], topics=[], from_block=1, to_block=10)
            self.assert_secrets_absent(raised.exception)
        finally:
            await endpoint.close()

    async def test_client_failover_error_graph_never_leaks_rpc_url(self) -> None:
        def raise_connect_error(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError(f"failed connecting to {request.url}", request=request)

        client = EVMRPCClient(chain_id=137, rpc_urls=[self.keyed_rpc_url])
        await client.endpoints[0].close()
        client.endpoints[0] = EVMRPCEndpoint(
            self.keyed_rpc_url,
            chain_id=137,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(raise_connect_error)),
        )
        try:
            with self.assertRaises(httpx2.TransportError) as raised:
                await client.call_with_failover(lambda endpoint: endpoint.read_chain_id())
            self.assert_secrets_absent(raised.exception)
        finally:
            await client.close()
