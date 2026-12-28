"""Manual Arbitrum fork e2e: with the sequencer down or recovering there is no quote, despite a healthy fallback RPC.

Run with PAY_E2E_FORK_CHAIN=arbitrum. It changes only the fork's uptime-feed code and restores it afterwards; no
transaction goes to mainnet.
"""

import argparse
import asyncio
from datetime import UTC, datetime
from pathlib import Path
import time

from eth_abi import encode
from flow_command import Scenarios
from fork_stack import ForkStack
import httpx
import uvloop

# Standalone runner, like the other manually invoked fork flows.
# ruff: noqa: INP001

UPTIME_FEED_ADDRESS = "0xFdB631F5EE196F0ed6FAa767959853A9F217697D"


class ArbitrumSequencerScenarios:
    """The one scenario of this flow."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks

    def scenarios(self) -> Scenarios:
        return {
            "scenario_sequencer_error_blocks_a_healthy_fallback": (
                self.scenario_sequencer_error_blocks_a_healthy_fallback
            ),
        }

    async def scenario_sequencer_error_blocks_a_healthy_fallback(self) -> dict[str, object]:
        """No quote while the uptime feed says down, just recovered or never set; a quote again once it is healthy."""
        chain = self.stack.chain
        invoice = await self.stack.api.create_invoice(amount="1", currency="USD", asset_symbols=["ETH", "USDC"])
        # The second endpoint really reports up on mainnet. Before the fix its answer could override the fork's down.
        self.stack.environment.write_setting(
            "PAY_PRICE_RPC_URLS_LOCAL_ARBITRUM_FORK",
            value="http://anvil:8545,https://arbitrum-one-rpc.publicnode.com",
        )
        await self.stack.compose.run("up", "-d", "--no-deps", "--force-recreate", "api")
        await self.wait_for_restarted_api()
        original_code = await chain.call("eth_getCode", UPTIME_FEED_ADDRESS, "latest")
        labels_without_price = []
        try:
            for label, answer, started_at in (
                ("down", 1, self.read_unix_time() - 7200),
                ("recovery_grace", 0, self.read_unix_time() - 60),
                ("uninitialized", 0, 0),
                ("healthy", 0, self.read_unix_time() - 7200),
            ):
                await self.set_uptime_round(answer=answer, started_at=started_at)
                await self.stack.compose.run("exec", "-T", "redis", "redis-cli", "FLUSHDB")
                reply = await self.stack.http_client.post(
                    f"{self.stack.api.url}/public/invoices/{invoice['id']}/payment-option",
                    json={"chain_id": chain.network.chain_key, "asset_symbol": "ETH"},
                    headers=self.stack.api.account_headers,
                )
                expected_status = 200 if label == "healthy" else 503
                self.checks.require(
                    reply.status_code == expected_status,
                    message=f"{label}: got {reply.status_code}, expected {expected_status}",
                )
                if label != "healthy":
                    self.checks.require(
                        reply.json().get("detail") == "price_unavailable", message=f"{label}: wrong error code"
                    )
                    labels_without_price.append(label)
        finally:
            await chain.call("anvil_setCode", UPTIME_FEED_ADDRESS, original_code)
        return {"invoice_id": invoice["id"], "price_unavailable": labels_without_price, "healthy_quote_accepted": True}

    async def wait_for_restarted_api(self) -> None:
        deadline = time.monotonic() + 30
        while True:
            try:
                if (await self.stack.http_client.get(f"{self.stack.api.url}/health")).status_code == 200:
                    return
            except httpx.TransportError:
                self.stack.log.write("waiting_for_api_restart")
            self.checks.require(time.monotonic() < deadline, message="API did not restart")
            await asyncio.sleep(1)

    async def set_uptime_round(self, *, answer: int, started_at: int) -> None:
        """What the fork's uptime feed answers from now on: 1 is down, 0 is up since ``started_at``."""
        round_data = encode(
            ["uint80", "int256", "uint256", "uint256", "uint80"], [1, answer, started_at, self.read_unix_time(), 1]
        )
        # Runtime copies and returns the five ABI words, exactly as latestRoundData does.
        await self.stack.chain.call(
            "anvil_setCode", UPTIME_FEED_ADDRESS, "0x60a0600c60003960a06000f3" + round_data.hex()
        )

    def read_unix_time(self) -> int:
        return int(datetime.now(UTC).timestamp())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch-folder", type=Path, required=True)
    options = parser.parse_args()
    stack = ForkStack(options.scratch_folder, keep_stack=False)
    stack.checks.require(
        stack.chain.network.chain_key == "local_arbitrum_fork", message="this flow requires the Arbitrum fork"
    )
    raise SystemExit(uvloop.run(stack.run_scenarios(ArbitrumSequencerScenarios(stack).scenarios())))
