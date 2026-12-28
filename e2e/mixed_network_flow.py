"""Mixed-network end-to-end run on two anvil forks, Polygon and Arbitrum One (PLAN.md sections 12 and 15). Run by hand
when the payer-picks-the-network flow changes:

    PAY_E2E_FORK_CHAIN=mixed uv run --project backend python e2e/mixed_network_flow.py \\
        [--scratch-folder DIR] [--keep-stack] [--scenario NAME]

`PAY_E2E_STACK_NAME`, `PAY_E2E_API_PORT`, `PAY_E2E_ANVIL_PORT` and `PAY_E2E_ANVIL_ARBITRUM_PORT` give parallel runs their
own stack (e2e/fork_stack.py). The stack, the signed-up account (a virtual passkey in headless Chromium), the watcher and
the operator's sweeps are the real system; payers are fresh local keys and the money is fork money. Pages run at 390 px.
Both networks read live prices over public endpoints, so the quotes are real and move.

1. Estimates (API): an account invoice offers coins on both networks. It names no network (`chain` is null) until the
   pick; its options start with the first network asked for, whichever that is (the stored `chain_key` is that one's
   too), and a pick names the picked one. Every option is priced by its own network's Chainlink feed (read here
   independently over the same public endpoints), the same stablecoin asks the same on both, and the quote after a pick
   uses the picked network's price.
2. Quantity-1 link, two payers on different networks at once: exactly one 201 and one 409 `sold_out`; the slot stays held
   (the page says "All taken for now", a later request is refused too); once the holder's invoice expires unpaid the slot
   is free again (the account's view says so, the page offers both networks again) and a payer takes it by tapping.
3. A visitor makes a $5 invoice on `/` (both networks ticked), the payer sees "USDC · Polygon" and "USDC · Arbitrum" rows
   side by side and no address; the forward button names the coin and the network before the address shows; the payer
   picks Arbitrum USDC, sends it with the Arbitrum fork slowed down: "Confirming", then "Paid", then the operator's sweep
   is final on Arbitrum and the destination holds the USDC there and none on Polygon.
4. The same on Polygon: Polygon USDC picked, paid, swept.
5. The pair is one-way: two picks of different networks at the same moment get one 200 and one 409
   `invoice_state_conflict`, the invoice keeps the winner's network, and the same pick again is refused; a second
   browser tab left on the picker is told a coin was already picked and then shows only the winner's network.
6. A signed-in maker ticks coins per network on `/` (Polygon USDC and USDC.e, Arbitrum ETH and USDT); the account's saved
   coins are exactly those, the invoice offers exactly those four pairs, and a reload of `/` shows them again.
7. A coin-priced maker (currency USDC) starts with two networks, the currency leaves one network, and the maker switches
   it to Arbitrum: the invoice is made on Arbitrum.
8. Per-network defaults (API): with 60 minutes and 0.5% saved on Polygon and 20 minutes and 2% on Arbitrum, an invoice
   offering both made without terms waits 60 minutes for the pick, keeps both networks' terms, and the Arbitrum pick
   gives it 20 minutes from the pick and 2%, even after the settings changed; a Polygon-only one gets 60 minutes and
   0.5%.

Screenshots, the log and the results go to the scratch folder. Nothing is sent to a real network.
"""

import sys

from flow_command import FlowCommand
from fork_stack import ForkStack
from mixed_network_scenarios import MixedNetworkScenarios
from playwright.async_api import async_playwright
import uvloop


class MixedNetworkFlow:
    """One run: the stack with both forks, and one Chromium for every scenario."""

    def __init__(self) -> None:
        self.command = FlowCommand(flow_name="mixed_network_flow", description=(__doc__ or "").splitlines()[0])

    async def run(self) -> int:
        """The process exit code."""
        options = self.command.parse_options()
        stack = ForkStack(options.scratch_folder, keep_stack=options.keep_stack)
        if stack.chains.selection != "mixed":
            self.command.parser.error("run with PAY_E2E_FORK_CHAIN=mixed: this run needs both forks")
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                scenarios = self.command.select_scenarios(
                    MixedNetworkScenarios(stack, browser=browser).scenarios(), scenario_names=options.scenario_names
                )
                return await stack.run_scenarios(scenarios, browser=browser)
            finally:
                await browser.close()


if __name__ == "__main__":
    sys.exit(uvloop.run(MixedNetworkFlow().run()))
