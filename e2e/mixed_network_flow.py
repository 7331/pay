"""Mixed-network end-to-end run on two anvil forks, Polygon and Arbitrum One, by hand when the network choice changes.

    PAY_E2E_FORK_CHAIN=mixed uv run --project backend python e2e/mixed_network_flow.py \
        [--scratch-folder DIR] [--keep-stack] [--scenario NAME]

Both networks read live prices over public endpoints, so the quotes are real and move. Payers are fresh local keys, the
pages run at 390 px, and nothing is sent to a real network.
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
