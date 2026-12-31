from collections.abc import Sequence
from itertools import batched
import math

from app.infrastructure.evm_rpc_api import multicall3_codec
from app.infrastructure.evm_rpc_api.client import EVMRPCClient
from app.infrastructure.evm_rpc_api.endpoint import EVMRPCEndpoint
from app.infrastructure.evm_rpc_api.models import Multicall3Call, Multicall3Result
from app.infrastructure.evm_rpc_api.multicall3_codec import MULTICALL3_CHUNK_SIZE
from app.payments.chains.models import AssetConfiguration, EVMChainConfiguration

# A scan spreads one pass over this share of its interval worth of ticks: a tick takes longer than
# `poll_interval_seconds`, so pacing for the whole interval would overrun it (2026-10-09).
PASS_SHARE_OF_INTERVAL = 0.5


class HolderBalanceReader:
    """Reads what many addresses hold in one ``aggregate3``, and how many of them a scan reads a tick."""

    async def read_holder_balances(
        self,
        endpoint: EVMRPCEndpoint,
        *,
        holder_addresses: Sequence[str],
        assets: Sequence[AssetConfiguration],
        block_hash: str | None,
    ) -> list[dict[str, int | None]]:
        """Per address, in the order given, its balance by coin symbol; None for a coin whose call failed."""
        calls = self.build_balance_calls(holder_addresses, assets=assets)
        return self.decode_balances(await endpoint.aggregate3(calls, block_hash=block_hash), assets=assets)

    async def read_confirmed_holder_balances(
        self,
        endpoint: EVMRPCEndpoint,
        *,
        rpc_client: EVMRPCClient,
        holder_addresses: Sequence[str],
        assets: Sequence[AssetConfiguration],
        block_hash: str,
    ) -> list[dict[str, int | None]]:
        """The same, once a second provider shows the balances too: for money that is about to count."""
        calls = self.build_balance_calls(holder_addresses, assets=assets)
        results = await endpoint.aggregate3(calls, block_hash=block_hash)
        await rpc_client.confirm_balances(endpoint, calls=calls, results=results, block_hash=block_hash)
        return self.decode_balances(results, assets=assets)

    def build_balance_calls(
        self, holder_addresses: Sequence[str], *, assets: Sequence[AssetConfiguration]
    ) -> list[Multicall3Call]:
        return [
            multicall3_codec.encode_balance_call(holder_address, token_address=asset.token_address)
            for holder_address in holder_addresses
            for asset in assets
        ]

    def decode_balances(
        self, results: Sequence[Multicall3Result], *, assets: Sequence[AssetConfiguration]
    ) -> list[dict[str, int | None]]:
        return [
            {
                asset.symbol: multicall3_codec.decode_uint256_result(result)
                for asset, result in zip(assets, holder_results, strict=True)
            }
            for holder_results in batched(results, len(assets), strict=True)
        ]

    def count_holders_per_chunk(self, chain: EVMChainConfiguration) -> int:
        """How many addresses one ``aggregate3`` eth_call reads in every coin of the chain."""
        return max(1, MULTICALL3_CHUNK_SIZE // len(chain.assets))

    def count_holders_per_tick(
        self, chain: EVMChainConfiguration, *, holder_count: int, interval_seconds: float
    ) -> int:
        """Addresses a tick so a pass over all of them ends within ``PASS_SHARE_OF_INTERVAL``, at least one chunk's
        worth (fewer saves nothing)."""
        ticks_per_pass = max(1, math.floor(interval_seconds * PASS_SHARE_OF_INTERVAL / chain.poll_interval_seconds))
        return max(self.count_holders_per_chunk(chain), math.ceil(holder_count / ticks_per_pass))
