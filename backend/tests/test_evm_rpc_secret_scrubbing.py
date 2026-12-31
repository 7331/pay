"""Proves an API key carried in an EVM RPC URL never escapes on an exception's message, request, response, or cause."""

import unittest

import httpx

from app.infrastructure.evm_rpc_api.client import EVMRPCClient
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from tests.rpc_replies import answer_chain_id

PATH_MARKER = "rpc-path-credential-98765"
QUERY_MARKER = "rpc-query-credential-54321"
KEYED_RPC_URL = f"https://rpc.example.com/v2/{PATH_MARKER}?apiKey={QUERY_MARKER}"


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
            case httpx.Request() | httpx.Response() | httpx.URL():
                texts.append(str(current))
                texts.append(repr(current))
                pending.extend(vars(current).values())
            case _:
                texts.append(repr(current))
    return texts


class TestEVMRPCSecretScrubbing(unittest.IsolatedAsyncioTestCase):
    def assert_secrets_absent(self, error: BaseException) -> None:
        combined = "\n".join(collect_exception_strings(error))
        self.assertNotIn(PATH_MARKER, combined)
        self.assertNotIn(QUERY_MARKER, combined)

    async def test_connect_error_never_leaks_rpc_url(self) -> None:
        def raise_connect_error(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"failed connecting to {request.url}", request=request)

        endpoint = EVMRPCEndpoint(
            KEYED_RPC_URL,
            chain_id=137,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(raise_connect_error)),
        )
        try:
            with self.assertRaises(httpx.TransportError) as raised:
                await endpoint.read_chain_id()
            self.assert_secrets_absent(raised.exception)
            self.assertIsNone(raised.exception.__cause__)
            self.assertIsNone(raised.exception.__context__)
        finally:
            await endpoint.close()

    async def test_timeout_error_never_leaks_rpc_url(self) -> None:
        def raise_timeout(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout(f"timed out at {request.url}", request=request)

        endpoint = EVMRPCEndpoint(
            KEYED_RPC_URL, chain_id=137, http_client=httpx.AsyncClient(transport=httpx.MockTransport(raise_timeout))
        )
        try:
            with self.assertRaises(httpx.ReadTimeout) as raised:
                await endpoint.read_chain_id()
            self.assert_secrets_absent(raised.exception)
        finally:
            await endpoint.close()

    async def test_http_status_and_bad_json_never_leak_rpc_url(self) -> None:
        def return_500_with_url(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text=f"upstream failed for {KEYED_RPC_URL}")

        endpoint = EVMRPCEndpoint(
            KEYED_RPC_URL,
            chain_id=137,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(return_500_with_url)),
        )
        try:
            with self.assertRaises(httpx.RemoteProtocolError) as raised:
                await endpoint.read_chain_id()
            self.assert_secrets_absent(raised.exception)
        finally:
            await endpoint.close()

        def return_html_200(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=f"<html>bad gateway for {KEYED_RPC_URL}</html>")

        endpoint = EVMRPCEndpoint(
            KEYED_RPC_URL, chain_id=137, http_client=httpx.AsyncClient(transport=httpx.MockTransport(return_html_200))
        )
        try:
            with self.assertRaises(httpx.DecodingError) as raised:
                await endpoint.read_chain_id()
            self.assert_secrets_absent(raised.exception)
        finally:
            await endpoint.close()

    async def test_read_logs_transport_and_status_errors_never_leak_rpc_url(self) -> None:
        def raise_connect_error(request: httpx.Request) -> httpx.Response:
            if (chain_id_reply := answer_chain_id(request, chain_id=137)) is not None:
                return chain_id_reply
            raise httpx.ConnectError(f"failed connecting to {request.url}", request=request)

        endpoint = EVMRPCEndpoint(
            KEYED_RPC_URL,
            chain_id=137,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(raise_connect_error)),
        )
        try:
            with self.assertRaises(httpx.TransportError) as raised:
                await endpoint.read_logs(addresses=[], topics=[], from_block=1, to_block=10)
            self.assert_secrets_absent(raised.exception)
        finally:
            await endpoint.close()

        def return_502(request: httpx.Request) -> httpx.Response:
            if (chain_id_reply := answer_chain_id(request, chain_id=137)) is not None:
                return chain_id_reply
            return httpx.Response(502, text=f"bad gateway {KEYED_RPC_URL}")

        endpoint = EVMRPCEndpoint(
            KEYED_RPC_URL, chain_id=137, http_client=httpx.AsyncClient(transport=httpx.MockTransport(return_502))
        )
        try:
            with self.assertRaises(httpx.TransportError) as raised:
                await endpoint.read_logs(addresses=[], topics=[], from_block=1, to_block=10)
            self.assert_secrets_absent(raised.exception)
        finally:
            await endpoint.close()

    async def test_client_failover_error_graph_never_leaks_rpc_url(self) -> None:
        def raise_connect_error(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"failed connecting to {request.url}", request=request)

        client = EVMRPCClient(chain_id=137, rpc_urls=[KEYED_RPC_URL])
        await client.endpoints[0].close()
        client.endpoints[0] = EVMRPCEndpoint(
            KEYED_RPC_URL,
            chain_id=137,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(raise_connect_error)),
        )
        try:
            with self.assertRaises(httpx.TransportError) as raised:
                await client.call_with_failover(lambda endpoint: endpoint.read_chain_id())
            self.assert_secrets_absent(raised.exception)
        finally:
            await client.close()
