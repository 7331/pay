"""A chain's EVM JSON-RPC endpoints, knowing nothing about invoices.

``EvmRpcClient`` holds a chain's endpoint list in failover order. A watcher tick takes one ``EvmRpcEndpoint`` with
``endpoint_for_tick`` and makes every call of the tick through it; a tick that fails calls ``fail_over`` so the next
tick uses the next endpoint (PLAN.md section 5: failover switches between ticks, never inside one).
"""

from collections.abc import Awaitable, Callable, Sequence

from app.infrastructure.evm_rpc_api.endpoint import EvmRpcEndpoint
from app.infrastructure.evm_rpc_api.enums import EvmRpcFailureKind
from app.infrastructure.evm_rpc_api.failure_builder import EvmRpcFailureBuilder
from app.infrastructure.evm_rpc_api.failure_reader import EvmRpcFailureReader


class EvmRpcClient:
    """A chain's endpoints in failover order; the current one serves whole ticks."""

    def __init__(self, *, chain_id: int, rpc_urls: Sequence[str]) -> None:
        if not rpc_urls:
            raise ValueError("an EVM chain needs at least one RPC URL")
        self.chain_id = chain_id
        self.endpoints = [EvmRpcEndpoint(rpc_url) for rpc_url in rpc_urls]
        self.current_endpoint_index = 0

    def endpoint_for_tick(self) -> EvmRpcEndpoint:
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

    async def call_with_failover[T](self, call: Callable[[EvmRpcEndpoint], Awaitable[T]]) -> T:
        """For request-side reads (not watcher ticks): try each endpoint once, failing over on an unavailable one."""
        for _ in self.endpoints:
            try:
                return await call(self.endpoint_for_tick())
            except ConnectionError as error:
                if not EvmRpcFailureReader().is_unavailable(error):
                    raise
                self.fail_over()
        raise EvmRpcFailureBuilder().build(
            EvmRpcFailureKind.UNAVAILABLE, message="no RPC endpoint of the chain answered"
        )

    async def call_on_each_endpoint_until_found[T](
        self, call: Callable[[EvmRpcEndpoint], Awaitable[T | None]]
    ) -> T | None:
        """For lookups one endpoint may not know (a transaction another node has not seen): ask each endpoint in
        turn and return the first answer that is not None. None when every endpoint that answered knew nothing; an
        unavailable endpoint is skipped, and only when none answered at all is that an error."""
        any_endpoint_answered = False
        for endpoint in self.endpoints:
            try:
                found = await call(endpoint)
            except ConnectionError as error:
                if not EvmRpcFailureReader().is_unavailable(error):
                    raise
                continue
            any_endpoint_answered = True
            if found is not None:
                return found
        if not any_endpoint_answered:
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.UNAVAILABLE, message="no RPC endpoint of the chain answered"
            )
        return None

    async def read_highest_transaction_counts(self, addresses: Sequence[str], *, block_tag: str) -> list[int]:
        """Each address's highest ``eth_getTransactionCount`` at ``block_tag`` among the endpoints that answer (one
        batch each), in request order: a lagging node's lower count would look like nonces never used. An
        unavailable endpoint is skipped; only when none answered is that an error."""
        highest_counts: list[int] | None = None
        for endpoint in self.endpoints:
            try:
                counts = await endpoint.read_transaction_counts(addresses, block_tag=block_tag)
            except ConnectionError as error:
                if not EvmRpcFailureReader().is_unavailable(error):
                    raise
                continue
            highest_counts = (
                counts
                if highest_counts is None
                else [max(highest, count) for highest, count in zip(highest_counts, counts, strict=True)]
            )
        if highest_counts is None:
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.UNAVAILABLE, message="no RPC endpoint of the chain answered eth_getTransactionCount"
            )
        return highest_counts

    async def verify_chain_id(self) -> None:
        """Refuse an endpoint that serves another chain; at least one endpoint must answer. An unreachable endpoint
        is skipped (it may come back), and the first one that answers becomes current."""
        first_answering_index: int | None = None
        for endpoint_index, endpoint in enumerate(self.endpoints):
            try:
                served_chain_id = await endpoint.read_chain_id()
            except ConnectionError as error:
                if not EvmRpcFailureReader().is_unavailable(error):
                    raise
                continue
            if served_chain_id != self.chain_id:
                raise EvmRpcFailureBuilder().build(
                    EvmRpcFailureKind.CHAIN_MISMATCH,
                    message=f"{endpoint.rpc_url} serves chain {served_chain_id}, configured {self.chain_id}",
                )
            if first_answering_index is None:
                first_answering_index = endpoint_index
        if first_answering_index is None:
            raise EvmRpcFailureBuilder().build(
                EvmRpcFailureKind.UNAVAILABLE, message="no RPC endpoint of the chain answered eth_chainId"
            )
        self.current_endpoint_index = first_answering_index

    async def close(self) -> None:
        for endpoint in self.endpoints:
            await endpoint.close()
