"""One chain's nodes in failover order. A watcher tick makes every call through one node, so it never mixes two views of
the chain, and a tick that fails moves the next one to the next node. A public node can lie, so before money counts a
node of another provider has to show the same; a trusted node is enough on its own."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence

from eth_utils import to_checksum_address
import httpx
import structlog

from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import (
    BlockHead,
    BlockHeads,
    ChainTransfer,
    LogEntry,
    MinedTransaction,
    Multicall3Call,
    Multicall3Result,
    NativeTransfer,
    TransactionReceipt,
)
from app.infrastructure.evm_rpc_api.multicall3_codec import TRANSFER_TOPIC

logger = structlog.get_logger(__name__)


# ERC-20 Transfer(address indexed from, address indexed to, uint256 value): three topics. ERC-721's has four.
ERC20_TRANSFER_TOPIC_COUNT = 3


def build_token_transfer(entry: LogEntry) -> ChainTransfer:
    """What an ERC-20 Transfer log moved."""
    return ChainTransfer(
        transaction_hash=entry.transaction_hash,
        block_hash=entry.block_hash,
        token_address=to_checksum_address(entry.address),
        log_index=entry.log_index,
        sender=to_checksum_address("0x" + entry.topics[1][-40:]),
        recipient=to_checksum_address("0x" + entry.topics[2][-40:]),
        amount=int(entry.data, 16) if entry.data not in {"", "0x"} else 0,
    )


def build_native_transfer(transfer: NativeTransfer) -> ChainTransfer:
    """What a transaction to an address moved itself."""
    if transfer.recipient is None:
        raise ValueError("a contract creation pays no address")
    return ChainTransfer(
        transaction_hash=transfer.transaction_hash,
        block_hash=transfer.block_hash,
        token_address=None,
        log_index=-1,
        sender=transfer.sender,
        recipient=transfer.recipient,
        amount=transfer.value,
    )


class EVMRPCClient:
    """A chain's endpoints in failover order; the current one serves whole ticks."""

    def __init__(self, *, chain_id: int, rpc_urls: Sequence[str], trusted_rpc_urls: Sequence[str] = ()) -> None:
        if not rpc_urls and not trusted_rpc_urls:
            raise ValueError("an EVM chain needs at least one RPC URL")
        self.chain_id = chain_id
        # The trusted ones first: they are asked first, for a tick and for a second opinion.
        self.endpoints = [
            *(EVMRPCEndpoint(rpc_url, chain_id=chain_id, is_trusted=True) for rpc_url in trusted_rpc_urls),
            *(EVMRPCEndpoint(rpc_url, chain_id=chain_id) for rpc_url in rpc_urls),
        ]
        self.current_endpoint_index = 0
        # Arbitrum's stays the same for minutes, so most ticks need not ask a second provider again.
        self.agreed_finalized_block: BlockHead | None = None

    def endpoint_for_tick(self) -> EVMRPCEndpoint:
        return self.endpoints[self.current_endpoint_index]

    def fail_over(self) -> None:
        """The next endpoint in order that is not set aside for a rate limit. When every other one is: stay, unless
        this one is set aside too, then the one free soonest."""
        endpoint_count = len(self.endpoints)
        for step in range(1, endpoint_count):
            candidate_index = (self.current_endpoint_index + step) % endpoint_count
            if not self.endpoints[candidate_index].is_rate_limited():
                self.current_endpoint_index = candidate_index
                return
        if self.endpoints[self.current_endpoint_index].is_rate_limited():
            self.current_endpoint_index = min(
                range(endpoint_count), key=lambda index: self.endpoints[index].rate_limited_until
            )

    def move_on_to(self, endpoint_index: int, *, from_index: int) -> None:
        """Makes the endpoint that answered current when the one asked first did not. A read that never moved changes
        nothing, since somebody else may have left that endpoint meanwhile."""
        if endpoint_index != from_index:
            self.current_endpoint_index = endpoint_index

    async def call_with_failover[T](self, call: Callable[[EVMRPCEndpoint], Awaitable[T]]) -> T:
        """For request-side reads (not watcher ticks): try each endpoint once, the current one first. Requests run side
        by side, so each keeps its own place in the list."""
        first_index = self.current_endpoint_index
        last_error: httpx.HTTPError | None = None
        for step in range(len(self.endpoints)):
            endpoint_index = (first_index + step) % len(self.endpoints)
            try:
                answer = await call(self.endpoints[endpoint_index])
            except httpx.HTTPError as error:
                last_error = error
                continue
            self.move_on_to(endpoint_index, from_index=first_index)
            return answer
        raise httpx.TransportError("no RPC endpoint of the chain answered") from last_error

    async def call_on_each_endpoint_until_found[T](
        self, call: Callable[[EVMRPCEndpoint], Awaitable[T | None]]
    ) -> T | None:
        """For lookups one endpoint may not know (a transaction another node has not seen): ask each endpoint in
        turn and return the first answer that is not None. None when every endpoint that answered knew nothing; an
        unavailable endpoint is skipped, and only when none answered at all is that an error."""
        any_endpoint_answered = False
        last_error: httpx.HTTPError | None = None
        for endpoint in self.endpoints:
            try:
                found = await call(endpoint)
            except httpx.HTTPError as error:
                last_error = error
                continue
            any_endpoint_answered = True
            if found is not None:
                return found
        if not any_endpoint_answered:
            raise httpx.TransportError("no RPC endpoint of the chain answered") from last_error
        return None

    async def read_highest_transaction_counts(self, addresses: Sequence[str], *, block_tag: str) -> list[int]:
        """Each address's highest ``eth_getTransactionCount`` at ``block_tag`` among the endpoints that answer (one
        batch each), in request order: a lagging node's lower count would look like nonces never used. An
        unavailable endpoint is skipped; only when none answered is that an error."""
        highest_counts: list[int] | None = None
        last_error: httpx.HTTPError | None = None
        for endpoint in self.endpoints:
            try:
                counts = await endpoint.read_transaction_counts(addresses, block_tag=block_tag)
            except httpx.HTTPError as error:
                last_error = error
                continue
            highest_counts = (
                counts
                if highest_counts is None
                else [max(highest, count) for highest, count in zip(highest_counts, counts, strict=True)]
            )
        if highest_counts is None:
            raise httpx.TransportError("no RPC endpoint of the chain answered eth_getTransactionCount") from last_error
        return highest_counts

    # The second opinion: what ``source`` answered, asked again of nodes of other providers

    def list_endpoints_of_other_providers(self, source: EVMRPCEndpoint) -> list[EVMRPCEndpoint]:
        return [endpoint for endpoint in self.endpoints if endpoint.provider != source.provider]

    async def agree_on_finalized_block(
        self, source: EVMRPCEndpoint, *, block_heads: BlockHeads, lowest_block_number: int | None
    ) -> BlockHeads:
        """``block_heads`` with the lower of the two finalized blocks ``source`` and another provider name, once both
        have that same block. A provider still below ``lowest_block_number`` is passed over."""
        if source.is_trusted or block_heads.finalized == self.agreed_finalized_block:
            return block_heads
        last_error: httpx.HTTPError | None = None
        for endpoint in self.list_endpoints_of_other_providers(source):
            try:
                other_finalized = (await endpoint.read_block_heads()).finalized
                if lowest_block_number is not None and other_finalized.number < lowest_block_number:
                    continue
                if other_finalized.number < block_heads.finalized.number:
                    agreed_block, higher_endpoint = other_finalized, source
                else:
                    agreed_block, higher_endpoint = block_heads.finalized, endpoint
                (same_block,) = await higher_endpoint.read_block_heads_by_number([agreed_block.number])
            except httpx.HTTPError as error:
                last_error = error
                continue
            if same_block.hash == agreed_block.hash:
                self.agreed_finalized_block = agreed_block
                return BlockHeads(latest=block_heads.latest, finalized=agreed_block)
            self.log_disagreement(source, other_endpoint=endpoint, subject="finalized block")
            if endpoint.is_trusted:
                break
        raise httpx.TransportError("no second RPC provider has the same finalized block") from last_error

    async def confirm_answer[T](
        self, source: EVMRPCEndpoint, *, answer: T, read: Callable[[EVMRPCEndpoint], Awaitable[T]], subject: str
    ) -> None:
        """Raises unless another provider reads the same; a trusted node's answer settles it either way."""
        if source.is_trusted:
            return
        last_error: httpx.HTTPError | None = None
        for endpoint in self.list_endpoints_of_other_providers(source):
            try:
                other_answer = await read(endpoint)
            except httpx.HTTPError as error:
                last_error = error
                continue
            if other_answer == answer:
                return
            self.log_disagreement(source, other_endpoint=endpoint, subject=subject)
            if endpoint.is_trusted:
                break
        raise httpx.TransportError(f"no second RPC provider shows the same {subject}") from last_error

    async def confirm_balances(
        self,
        source: EVMRPCEndpoint,
        *,
        calls: Sequence[Multicall3Call],
        results: Sequence[Multicall3Result],
        block_hash: str,
    ) -> None:
        """Only the balances above zero: a node that hides money delays it, one that invents money must not pass."""
        held = [(call, result) for call, result in zip(calls, results, strict=True) if any(result.return_data)]
        if not held:
            return
        held_calls = [call for call, _ in held]
        await self.confirm_answer(
            source,
            answer=[result for _, result in held],
            read=lambda endpoint: endpoint.aggregate3(held_calls, block_hash=block_hash),
            subject="balances",
        )

    async def find_confirmed_transfers(
        self, source: EVMRPCEndpoint, *, transfers: set[ChainTransfer]
    ) -> set[ChainTransfer]:
        """Those of ``transfers`` another provider shows too. Raises only when no other provider answered."""
        if source.is_trusted or not transfers:
            return transfers
        confirmed: set[ChainTransfer] = set()
        any_provider_answered = False
        last_error: httpx.HTTPError | None = None
        for endpoint in self.list_endpoints_of_other_providers(source):
            try:
                confirmed |= transfers & await self.read_transfers_again(endpoint, transfers=transfers - confirmed)
            except httpx.HTTPError as error:
                last_error = error
                continue
            any_provider_answered = True
            if confirmed == transfers:
                return confirmed
            self.log_disagreement(source, other_endpoint=endpoint, subject="transfers")
            if endpoint.is_trusted:
                return confirmed
        if not any_provider_answered:
            raise httpx.TransportError("no second RPC provider answered about the transfers") from last_error
        return confirmed

    async def confirm_transfers(self, source: EVMRPCEndpoint, *, transfers: set[ChainTransfer]) -> None:
        if await self.find_confirmed_transfers(source, transfers=transfers) != transfers:
            raise httpx.TransportError("no second RPC provider shows the same transfers")

    async def read_transfers_again(
        self, endpoint: EVMRPCEndpoint, *, transfers: set[ChainTransfer]
    ) -> set[ChainTransfer]:
        """Everything the endpoint shows in the transactions of ``transfers``."""
        transaction_hashes = sorted({transfer.transaction_hash for transfer in transfers})
        native_transaction_hashes = {
            transfer.transaction_hash for transfer in transfers if transfer.token_address is None
        }
        found: set[ChainTransfer] = set()
        for transaction_hash, receipt in zip(
            transaction_hashes, await endpoint.read_transaction_receipts(transaction_hashes), strict=True
        ):
            if receipt is None:
                continue
            match (
                await endpoint.read_transaction_by_hash(transaction_hash)
                if transaction_hash in native_transaction_hashes
                else None
            ):
                case MinedTransaction() as transaction:
                    found |= self.list_transfers(receipt, transaction=transaction)
                case _:
                    found |= self.list_transfers(receipt, transaction=None)
        return found

    def list_transfers(
        self, receipt: TransactionReceipt, *, transaction: MinedTransaction | None
    ) -> set[ChainTransfer]:
        """The receipt's Transfer logs, and the native value of ``transaction``; nothing when it failed."""
        if not receipt.succeeded:
            return set()
        transfers = {
            build_token_transfer(entry)
            for entry in receipt.logs
            if len(entry.topics) == ERC20_TRANSFER_TOPIC_COUNT and entry.topics[0] == TRANSFER_TOPIC
        }
        if transaction is not None and transaction.recipient is not None and transaction.value > 0:
            transfers.add(build_native_transfer(transaction))
        return transfers

    def log_disagreement(self, source: EVMRPCEndpoint, *, other_endpoint: EVMRPCEndpoint, subject: str) -> None:
        logger.warning(
            "Another RPC provider does not show the same about final money; it counts once one does",
            chain_id=self.chain_id,
            subject=subject,
            source_host=source.host,
            other_host=other_endpoint.host,
        )

    # The start

    async def check_endpoint(self, endpoint: EVMRPCEndpoint) -> bool | None:
        """Whether the endpoint serves this chain; None when it did not answer."""
        try:
            return await endpoint.serves_configured_chain()
        except httpx.HTTPError:
            return None

    async def check_endpoints(self) -> list[str]:
        """At the start: the hosts that serve another chain, none when all is well. The first endpoint that answers
        becomes current. When none does the chain starts anyway, so its outage stops no other chain."""
        async with asyncio.TaskGroup() as task_group:
            tasks = [task_group.create_task(self.check_endpoint(endpoint)) for endpoint in self.endpoints]
        checks = [task.result() for task in tasks]
        if True in checks:
            self.current_endpoint_index = checks.index(True)
        elif False not in checks:
            logger.warning(
                "No RPC endpoint of the chain answered at the start; the chain works once one does",
                chain_id=self.chain_id,
                endpoint_hosts=[endpoint.host for endpoint in self.endpoints],
            )
        return [endpoint.host for endpoint, check in zip(self.endpoints, checks, strict=True) if check is False]

    async def close(self) -> None:
        for endpoint in self.endpoints:
            await endpoint.close()
