"""One chain's nodes in failover order. A watcher tick makes every call through one node, so it never mixes two views of
the chain, and a tick that fails moves the next one to the next node."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence

import httpx
import structlog

from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint

logger = structlog.get_logger(__name__)


class EVMRPCClient:
    """A chain's endpoints in failover order; the current one serves whole ticks."""

    def __init__(self, *, chain_id: int, rpc_urls: Sequence[str]) -> None:
        if not rpc_urls:
            raise ValueError("an EVM chain needs at least one RPC URL")
        self.chain_id = chain_id
        self.endpoints = [EVMRPCEndpoint(rpc_url, chain_id=chain_id) for rpc_url in rpc_urls]
        self.current_endpoint_index = 0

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
