"""The app starts with no chain at all, and a chain whose nodes are down stops no other one."""

from contextlib import AsyncExitStack
import os
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

import httpx

from app.config import read_application_settings
from app.infrastructure.evm_rpc_api.client import EVMRPCClient
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.lifespan.invoice_wiring_opener import InvoiceWiringOpener
from app.payments.chains.configuration import EnabledChainsReader
from app.payments.chains.heartbeat_service import WatcherHeartbeatService
from app.payments.chains.service import ChainsService
from app.watcher_healthcheck import WatcherHealthCheck
from tests.rpc_replies import answer_chain_id

POLYGON_CHAIN_ID = 137
ETHEREUM_CHAIN_ID = 1


class FakeNode:
    """A node that can be down, serves ``chain_id`` and answers every other request with block 16."""

    def __init__(self, *, chain_id: int = POLYGON_CHAIN_ID, is_down: bool = False) -> None:
        self.chain_id = chain_id
        self.is_down = is_down
        self.request_bodies: list[str] = []

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.request_bodies.append(request.content.decode())
        if self.is_down:
            raise httpx.ConnectError("down", request=request)
        if (chain_id_reply := answer_chain_id(request, chain_id=self.chain_id)) is not None:
            return chain_id_reply
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x10"})

    def count_requests(self, method: str) -> int:
        return sum(method in body for body in self.request_bodies)


class EnabledChainsTests(TestCase):
    def test_no_chain_is_on_by_default(self) -> None:
        for environment in ({}, {"PAY_ENABLED_CHAINS": ""}, {"PAY_ENABLED_CHAINS": " , "}):
            with self.subTest(environment=environment), patch.dict(os.environ, environment, clear=True):
                self.assertEqual(EnabledChainsReader().read_enabled_chains(), [])

    def test_an_unknown_chain_stops_the_start(self) -> None:
        with (
            patch.dict(os.environ, {"PAY_ENABLED_CHAINS": "polygon,polygone"}, clear=True),
            self.assertRaisesRegex(ValueError, "polygone"),
        ):
            EnabledChainsReader().read_enabled_chains()

    def test_monero_needs_no_other_chain(self) -> None:
        with patch.dict(os.environ, {"PAY_ENABLED_CHAINS": "monero"}, clear=True):
            self.assertEqual([chain.key for chain in EnabledChainsReader().read_enabled_chains()], ["monero"])


class ChainIDCheckTests(IsolatedAsyncioTestCase):
    async def open_client(self, *nodes: FakeNode) -> EVMRPCClient:
        client = EVMRPCClient(
            chain_id=POLYGON_CHAIN_ID, rpc_urls=[f"https://node-{index}.example" for index in range(len(nodes))]
        )
        await client.close()
        client.endpoints = [
            EVMRPCEndpoint(
                f"https://node-{index}.example",
                chain_id=POLYGON_CHAIN_ID,
                http_client=httpx.AsyncClient(transport=httpx.MockTransport(node.answer)),
            )
            for index, node in enumerate(nodes)
        ]
        self.addAsyncCleanup(client.close)
        return client

    async def test_a_chain_starts_while_all_its_nodes_are_down(self) -> None:
        node = FakeNode(is_down=True)
        client = await self.open_client(node)
        self.assertEqual(await client.check_endpoints(), [])
        with self.assertRaises(httpx.HTTPError):
            await client.endpoint_for_tick().call_method("eth_blockNumber", parameters=[])
        node.is_down = False
        for _ in range(2):
            self.assertEqual(await client.endpoint_for_tick().call_method("eth_blockNumber", parameters=[]), "0x10")
        # At the start, before the failed read, and once more when the node was back.
        self.assertEqual(node.count_requests("eth_chainId"), 3)

    async def test_the_first_node_that_answers_becomes_current(self) -> None:
        client = await self.open_client(FakeNode(is_down=True), FakeNode(), FakeNode())
        self.assertEqual(await client.check_endpoints(), [])
        self.assertEqual(client.current_endpoint_index, 1)

    async def test_a_node_on_another_chain_is_named(self) -> None:
        client = await self.open_client(FakeNode(), FakeNode(chain_id=ETHEREUM_CHAIN_ID))
        self.assertEqual(await client.check_endpoints(), ["node-1.example"])

    async def test_a_node_that_comes_back_on_another_chain_is_never_used(self) -> None:
        wrong_node = FakeNode(chain_id=ETHEREUM_CHAIN_ID, is_down=True)
        client = await self.open_client(wrong_node, FakeNode())
        self.assertEqual(await client.check_endpoints(), [])
        wrong_node.is_down = False
        client.current_endpoint_index = 0
        wrong_endpoint = client.endpoint_for_tick()
        with self.assertRaises(httpx.TransportError) as raised:
            await wrong_endpoint.read_logs(addresses=[], topics=[], from_block=1, to_block=2)
        # The watcher takes a RemoteProtocolError for the node's word on the range, and would only shorten its scan.
        self.assertNotIsInstance(raised.exception, httpx.RemoteProtocolError)
        with self.assertRaises(httpx.TransportError):
            await wrong_endpoint.call_method_batch("eth_getBalance", parameter_lists=[["0x0", "latest"]])
        answer = await client.call_with_failover(
            lambda endpoint: endpoint.call_method("eth_blockNumber", parameters=[])
        )
        self.assertEqual(answer, "0x10")
        self.assertEqual(client.current_endpoint_index, 1)
        self.assertEqual(wrong_node.count_requests("eth_chainId"), len(wrong_node.request_bodies))


class ChainClientsTests(IsolatedAsyncioTestCase):
    async def open_chain_clients(self, *, wrong_hosts: list[str]) -> int:
        """Opens Polygon, Arbitrum and Monero, each client finding ``wrong_hosts``; how many clients were checked."""
        environment = {
            "PAY_ENABLED_CHAINS": "polygon,arbitrum,monero",
            "DATABASE_URL": "local",
            "REDIS_URL": "local",
            "PAY_PUBLIC_BASE_URL": "http://localhost:18080",
            "PAY_INVOICE_SALT_SEED": "ab" * 32,
            "PAY_IP_HASH_SALT": "ab" * 32,
        }
        with patch.dict(os.environ, environment, clear=True):
            chains_service = ChainsService(chains=EnabledChainsReader().read_enabled_chains(), switched_off_chains=[])
            opener = InvoiceWiringOpener(application_settings=read_application_settings())
        with patch.object(EVMRPCClient, "check_endpoints", AsyncMock(return_value=wrong_hosts)) as check_endpoints:
            async with AsyncExitStack() as exit_stack:
                await opener.open_chain_clients(exit_stack, chains_service=chains_service)
        return check_endpoints.await_count

    async def test_chains_that_share_a_client_check_it_once(self) -> None:
        self.assertEqual(await self.open_chain_clients(wrong_hosts=[]), 2)

    async def test_a_node_on_another_chain_stops_the_start(self) -> None:
        with self.assertRaisesRegex(ValueError, "wrong.example"):
            await self.open_chain_clients(wrong_hosts=["wrong.example"])


class WatcherHealthCheckTests(IsolatedAsyncioTestCase):
    async def check_heartbeats(self, enabled_chains: str, *, ages: dict[str, float | None]) -> bool:
        environment = {
            "DATABASE_URL": "local",
            "REDIS_URL": "redis://localhost:1/0",
            "PAY_PUBLIC_BASE_URL": "http://localhost:18080",
            "PAY_ENABLED_CHAINS": enabled_chains,
        }
        with (
            patch.dict(os.environ, environment, clear=True),
            patch.object(WatcherHeartbeatService, "find_seconds_since_last_tick", AsyncMock(side_effect=ages.get)),
            patch("sys.stdout"),
        ):
            return await WatcherHealthCheck().check_heartbeats()

    async def test_healthy_while_any_chain_ticks_or_none_is_watched(self) -> None:
        self.assertTrue(await self.check_heartbeats("", ages={}))
        self.assertTrue(await self.check_heartbeats("polygon,arbitrum", ages={"polygon": None, "arbitrum": 2.0}))

    async def test_unhealthy_once_no_chain_ticks(self) -> None:
        self.assertFalse(await self.check_heartbeats("polygon,arbitrum", ages={"polygon": None, "arbitrum": 600.0}))
