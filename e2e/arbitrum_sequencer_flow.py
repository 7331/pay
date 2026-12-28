"""Manual Arbitrum fork e2e: a down or recovering sequencer refuses a quote despite a healthy fallback RPC.

Run with PAY_E2E_FORK_CHAIN=arbitrum. Changes only the fork's uptime-feed code, restores it afterwards, and
uses the real API, Multicall3, Redis and Postgres. No transaction goes to mainnet.
"""

import argparse
import asyncio
from functools import partial
from pathlib import Path
import time

from eth_abi import encode
from flow_checks import FlowChecks
from flow_command import Scenarios
from fork_chains import ForkChains
from fork_stack import ForkStack
from fork_stack_settings import ForkStackSettings
import httpx
from stack_addresses import StackAddresses
import uvloop

SETTINGS = ForkStackSettings()
CHAINS = ForkChains(SETTINGS)
NETWORK = CHAINS.primary
ADDRESSES = StackAddresses(SETTINGS)
CHECKS = FlowChecks()
API_URL = ADDRESSES.api_url
FORK_CHAIN_KEY = NETWORK.chain_key

# Standalone runner, like the other manually invoked fork flows.
# ruff: noqa: INP001

UPTIME_FEED_ADDRESS = "0xFdB631F5EE196F0ed6FAa767959853A9F217697D"


async def scenario_sequencer_refusal_blocks_a_healthy_fallback(context: ForkStack) -> dict[str, object]:
    invoice = await context.api.create_invoice(amount="1", currency="USD", asset_symbols=["ETH", "USDC"])
    # The second endpoint really reports up on mainnet. Before the fix its answer could override the fork's down.
    context.environment.write_setting(
        "PAY_PRICE_RPC_URLS_LOCAL_ARBITRUM_FORK",
        value="http://anvil:8545,https://arbitrum-one-rpc.publicnode.com",
    )
    await context.compose.run("up", "-d", "--no-deps", "--force-recreate", "api")
    deadline = time.monotonic() + 30
    while True:
        try:
            if (await context.http_client.get(f"{API_URL}/health")).status_code == 200:
                break
        except httpx.TransportError:
            context.log.write("waiting_for_api_restart")
        CHECKS.require(time.monotonic() < deadline, message="API did not restart")
        await asyncio.sleep(1)
    original_code = await context.chain.call("eth_getCode", UPTIME_FEED_ADDRESS, "latest")
    refusals = []
    try:
        for label, answer, started_at in (
            ("down", 1, int(time.time()) - 7200),
            ("recovery_grace", 0, int(time.time()) - 60),
            ("uninitialized", 0, 0),
            ("healthy", 0, int(time.time()) - 7200),
        ):
            round_data = encode(
                ["uint80", "int256", "uint256", "uint256", "uint80"], [1, answer, started_at, int(time.time()), 1]
            )
            # Runtime copies and returns the five ABI words, exactly as latestRoundData does.
            await context.chain.call(
                "anvil_setCode",
                UPTIME_FEED_ADDRESS,
                "0x60a0600c60003960a06000f3" + round_data.hex(),
            )
            await context.compose.run("exec", "-T", "redis", "redis-cli", "FLUSHDB")
            reply = await context.http_client.post(
                f"{API_URL}/public/invoices/{invoice['id']}/payment-option",
                json={"chain_id": FORK_CHAIN_KEY, "asset_symbol": "ETH"},
                headers=context.api.account_headers,
            )
            expected_status = 200 if label == "healthy" else 503
            CHECKS.require(
                reply.status_code == expected_status,
                message=f"{label}: got {reply.status_code}, expected {expected_status}",
            )
            if label != "healthy":
                CHECKS.require(reply.json().get("code") == "price_unavailable", message=f"{label}: wrong refusal")
                refusals.append(label)
    finally:
        await context.chain.call("anvil_setCode", UPTIME_FEED_ADDRESS, original_code)
    return {"invoice_id": invoice["id"], "refused": refusals, "healthy_quote_accepted": True}


class ArbitrumSequencerScenarios:
    """The one scenario of this flow."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack

    def scenarios(self) -> Scenarios:
        return {
            "scenario_sequencer_refusal_blocks_a_healthy_fallback": partial(
                scenario_sequencer_refusal_blocks_a_healthy_fallback, self.stack
            ),
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch-folder", type=Path, required=True)
    options = parser.parse_args()
    CHECKS.require(FORK_CHAIN_KEY == "local_arbitrum_fork", message="this flow requires the Arbitrum fork")
    stack = ForkStack(options.scratch_folder, keep_stack=False)
    raise SystemExit(uvloop.run(stack.run_scenarios(ArbitrumSequencerScenarios(stack).scenarios())))
