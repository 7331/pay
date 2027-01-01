"""Money seen through public nodes counts once two providers show the same; a trusted node is believed alone."""

from collections.abc import Sequence
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

import httpx2
from pydantic_core import from_json

from app.infrastructure.evm_rpc_api.client import EVMRPCClient
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import (
    BlockHead,
    BlockHeads,
    ChainTransfer,
    MinedTransaction,
    Multicall3Call,
    Multicall3Result,
    TransactionReceipt,
)
from app.infrastructure.evm_rpc_api.rpc_provider import find_rpc_provider
from app.payments.chains.enabled_chains import read_enabled_chains
from app.payments.chains.models import ChainConfiguration
from tests.rpc_replies import answer_chain_id


def build_block(number: int, *, fork: str = "") -> BlockHead:
    return BlockHead(number=number, hash=f"0x{number}{fork}", timestamp=number, base_fee_per_gas=0)


def build_balance(amount: int) -> Multicall3Result:
    return Multicall3Result(succeeded=True, return_data=amount.to_bytes(32, "big"))


class FakeEndpoint(EVMRPCEndpoint):
    """A node that says ``finalized_number`` is final, one address holds ``balance``, and a transfer moved
    ``transferred_amount``."""

    def __init__(
        self,
        host: str,
        *,
        is_trusted: bool = False,
        is_down: bool = False,
        finalized_number: int = 100,
        fork: str = "",
        balance: int = 7,
        transferred_amount: int | None = 5,
    ) -> None:
        super().__init__(f"https://{host}", chain_id=137, is_trusted=is_trusted, http_client=AsyncMock())
        self.is_down = is_down
        self.finalized_number = finalized_number
        self.fork = fork
        self.balance = balance
        self.transferred_amount = transferred_amount
        self.read_count = 0
        self.payer = "0x" + "1" * 40
        self.shop = "0x" + "2" * 40
        self.block_hash = "0x" + "b" * 64

    def answer_or_raise(self) -> None:
        self.read_count += 1
        if self.is_down:
            raise httpx2.ConnectError("down")

    async def read_block_heads(self) -> BlockHeads:
        self.answer_or_raise()
        return BlockHeads(latest=build_block(200), finalized=build_block(self.finalized_number, fork=self.fork))

    async def read_block_heads_by_number(self, block_numbers: Sequence[int]) -> list[BlockHead]:
        self.answer_or_raise()
        return [build_block(number, fork=self.fork) for number in block_numbers]

    async def aggregate3(self, calls: Sequence[Multicall3Call], *, block_hash: str | None) -> list[Multicall3Result]:
        self.answer_or_raise()
        if block_hash != self.block_hash:
            raise httpx2.RemoteProtocolError("no such block")
        return [build_balance(self.balance if call.call_data == b"held" else 0) for call in calls]

    async def read_transaction_receipts(self, transaction_hashes: Sequence[str]) -> list[TransactionReceipt | None]:
        self.answer_or_raise()
        if self.transferred_amount is None:
            return [None for _ in transaction_hashes]
        return [
            TransactionReceipt(
                transaction_hash=transaction_hash,
                succeeded=True,
                block_number=90,
                block_hash=self.block_hash,
                transaction_index=0,
                gas_used=21_000,
                effective_gas_price=1,
                logs=[],
            )
            for transaction_hash in transaction_hashes
        ]

    async def read_transaction_by_hash(self, transaction_hash: str) -> MinedTransaction | None:
        self.answer_or_raise()
        if self.transferred_amount is None:
            return None
        return MinedTransaction(
            transaction_hash=transaction_hash,
            sender=self.payer,
            recipient=self.shop,
            value=self.transferred_amount,
            block_number=90,
            block_hash=self.block_hash,
            transaction_index=0,
            nonce=0,
        )


class SecondOpinionTests(IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        node = FakeEndpoint("a.one")
        self.transfer = ChainTransfer(
            transaction_hash="0x" + "a" * 64,
            block_hash=node.block_hash,
            token_address=None,
            log_index=-1,
            sender=node.payer,
            recipient=node.shop,
            amount=5,
        )

    def open_client(self, *endpoints: FakeEndpoint) -> EVMRPCClient:
        client = EVMRPCClient(chain_id=137, rpc_urls=[f"https://{endpoint.host}" for endpoint in endpoints])
        client.endpoints = list(endpoints)
        return client

    async def agree_on_finalized_number(self, *endpoints: FakeEndpoint, lowest_block_number: int | None = None) -> int:
        client = self.open_client(*endpoints)
        agreed = await client.agree_on_finalized_block(
            endpoints[0], block_heads=await endpoints[0].read_block_heads(), lowest_block_number=lowest_block_number
        )
        return agreed.finalized.number

    async def confirm_balances(self, *endpoints: FakeEndpoint) -> None:
        source = endpoints[0]
        calls = [Multicall3Call(target=source.shop, call_data=call_data) for call_data in (b"held", b"empty")]
        await self.open_client(*endpoints).confirm_balances(
            source,
            calls=calls,
            results=await source.aggregate3(calls, block_hash=source.block_hash),
            block_hash=source.block_hash,
        )

    async def test_the_lower_finalized_block_counts(self) -> None:
        self.assertEqual(
            await self.agree_on_finalized_number(FakeEndpoint("a.one"), FakeEndpoint("b.two", finalized_number=98)), 98
        )
        self.assertEqual(
            await self.agree_on_finalized_number(FakeEndpoint("a.one"), FakeEndpoint("b.two", finalized_number=105)),
            100,
        )

    async def test_a_provider_that_is_down_behind_or_on_another_fork_is_passed_over(self) -> None:
        for passed_over in (
            FakeEndpoint("b.two", is_down=True),
            FakeEndpoint("b.two", finalized_number=50),
            FakeEndpoint("b.two", fork="fork"),
        ):
            with self.subTest(passed_over=vars(passed_over)):
                finalized_number = await self.agree_on_finalized_number(
                    FakeEndpoint("a.one"),
                    passed_over,
                    FakeEndpoint("c.three", finalized_number=99),
                    lowest_block_number=90,
                )
                self.assertEqual(finalized_number, 99)

    async def test_nothing_is_final_without_a_second_provider(self) -> None:
        sibling = FakeEndpoint("sibling.a.one")
        with self.assertRaises(httpx2.TransportError):
            await self.agree_on_finalized_number(FakeEndpoint("a.one"), sibling, FakeEndpoint("b.two", is_down=True))
        self.assertEqual(sibling.read_count, 0)

    async def test_a_finalized_block_is_agreed_on_once(self) -> None:
        source, other = FakeEndpoint("a.one"), FakeEndpoint("b.two")
        client = self.open_client(source, other)
        read_counts = []
        # The same block again, then a newer one, then the newer one's number on another fork.
        for finalized_number, fork in ((100, ""), (100, ""), (101, ""), (101, "fork")):
            source.finalized_number, source.fork = finalized_number, fork
            other.finalized_number, other.fork = finalized_number, fork
            await client.agree_on_finalized_block(
                source, block_heads=await source.read_block_heads(), lowest_block_number=None
            )
            read_counts.append(other.read_count)
        self.assertEqual(read_counts, [2, 2, 4, 6])

    async def test_a_trusted_source_asks_nobody(self) -> None:
        own_node = FakeEndpoint("node.own", is_trusted=True)
        other = FakeEndpoint("b.two", is_down=True)
        self.assertEqual(await self.agree_on_finalized_number(own_node, other), 100)
        await self.confirm_balances(own_node, other)
        client = self.open_client(own_node, other)
        self.assertEqual(await client.find_confirmed_transfers(own_node, transfers={self.transfer}), {self.transfer})
        self.assertEqual(other.read_count, 0)

    async def test_an_invented_balance_does_not_count(self) -> None:
        with self.assertRaises(httpx2.TransportError):
            await self.confirm_balances(FakeEndpoint("a.one", balance=9), FakeEndpoint("b.two"))
        await self.confirm_balances(FakeEndpoint("a.one"), FakeEndpoint("b.two", balance=9), FakeEndpoint("c.three"))

    async def test_empty_balances_need_no_second_opinion(self) -> None:
        other = FakeEndpoint("b.two", is_down=True)
        await self.confirm_balances(FakeEndpoint("a.one", balance=0), other)
        self.assertEqual(other.read_count, 0)

    async def test_a_trusted_node_settles_a_disagreement(self) -> None:
        public_node = FakeEndpoint("c.three", balance=9)
        with self.assertRaises(httpx2.TransportError):
            await self.confirm_balances(
                FakeEndpoint("a.one", balance=9), FakeEndpoint("node.own", is_trusted=True), public_node
            )
        self.assertEqual(public_node.read_count, 0)

    async def test_public_nodes_stand_in_for_a_trusted_one_that_is_down(self) -> None:
        await self.confirm_balances(
            FakeEndpoint("a.one"), FakeEndpoint("node.own", is_trusted=True, is_down=True), FakeEndpoint("b.two")
        )

    async def test_only_transfers_a_second_provider_shows_are_confirmed(self) -> None:
        source = FakeEndpoint("a.one")
        for other, confirmed in (
            (FakeEndpoint("b.two"), {self.transfer}),
            (FakeEndpoint("b.two", transferred_amount=4), set()),
            (FakeEndpoint("b.two", transferred_amount=None), set()),
        ):
            with self.subTest(transferred_amount=other.transferred_amount):
                client = self.open_client(source, other)
                self.assertEqual(await client.find_confirmed_transfers(source, transfers={self.transfer}), confirmed)
        with self.assertRaises(httpx2.TransportError):
            await self.open_client(source, FakeEndpoint("b.two", is_down=True)).find_confirmed_transfers(
                source, transfers={self.transfer}
            )


class SingleRequestBatchTests(IsolatedAsyncioTestCase):
    async def test_a_batch_of_one_goes_out_as_a_plain_request(self) -> None:
        payloads: list[object] = []

        def answer(request: httpx2.Request) -> httpx2.Response:
            if (chain_id_reply := answer_chain_id(request, chain_id=137)) is not None:
                return chain_id_reply
            payload = from_json(request.content)
            payloads.append(payload)
            return httpx2.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": "0x7"})

        async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as http_client:
            endpoint = EVMRPCEndpoint("https://node.example", chain_id=137, http_client=http_client)
            self.assertEqual(await endpoint.read_transaction_counts(["0x" + "1" * 40], block_tag="latest"), [7])
        self.assertEqual(len(payloads), 1)


class TrustedNodeConfigurationTests(TestCase):
    def read_chain(self, chain_key: str, **overrides: str) -> ChainConfiguration:
        with patch.dict("os.environ", {"PAY_ENABLED_CHAINS": chain_key, **overrides}, clear=True):
            (chain,) = read_enabled_chains()
        return chain

    def test_a_provider_is_the_registered_name_or_the_address(self) -> None:
        for rpc_url, provider in (
            ("https://polygon.drpc.org/key", "drpc.org"),
            ("https://ARBITRUM.dRPC.org", "drpc.org"),
            ("http://10.0.0.5:8545", "10.0.0.5"),
            ("http://bor:8545", "bor"),
        ):
            with self.subTest(rpc_url=rpc_url):
                self.assertEqual(find_rpc_provider(rpc_url), provider)

    def test_public_nodes_need_two_providers(self) -> None:
        one_provider = "https://a.example.org,https://b.example.org"
        with self.assertRaisesRegex(ValueError, "at least 2 providers"):
            self.read_chain("polygon", PAY_RPC_URLS_POLYGON=one_provider)
        with self.assertRaisesRegex(ValueError, "at least 2 operators"):
            self.read_chain("monero", PAY_MONERO_NODES_MONERO="https://a.example.org=a,https://b.example.org=a")

    def test_one_trusted_node_is_enough(self) -> None:
        chain = self.read_chain(
            "polygon", PAY_RPC_URLS_POLYGON="https://a.example.org", PAY_TRUSTED_RPC_URLS_POLYGON="http://bor:8545"
        )
        self.assertEqual(chain.model_dump()["trusted_rpc_urls"], ["http://bor:8545"])
        chain = self.read_chain(
            "monero",
            PAY_MONERO_NODES_MONERO="https://a.example.org=a",
            PAY_TRUSTED_MONERO_NODE_URLS_MONERO="http://monerod:18089",
        )
        self.assertEqual(
            [(node["url"], node["is_trusted"]) for node in chain.model_dump()["nodes"]],
            [("http://monerod:18089", True), ("https://a.example.org", False)],
        )

    def test_a_trusted_node_is_encrypted_or_on_a_private_network(self) -> None:
        for chain_key, variable_name in (
            ("polygon", "PAY_TRUSTED_RPC_URLS_POLYGON"),
            ("monero", "PAY_TRUSTED_MONERO_NODE_URLS_MONERO"),
        ):
            for node_url in ("https://node.example.org", "http://10.0.0.5:8545", "http://node:8545"):
                with self.subTest(chain_key=chain_key, node_url=node_url):
                    self.read_chain(chain_key, **{variable_name: node_url})
            for node_url in ("http://node.example.org", "http://8.8.8.8:8545", "node:8545"):
                with (
                    self.subTest(chain_key=chain_key, node_url=node_url),
                    self.assertRaisesRegex(ValueError, f"{variable_name}: entry 1 needs https"),
                ):
                    self.read_chain(chain_key, **{variable_name: node_url})
