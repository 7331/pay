"""Browser end-to-end run on an anvil fork of Polygon mainnet, by hand when a page or the flow behind it changes.

    uv run --project backend python e2e/browser_flow.py [--scratch-folder DIR] [--keep-stack] [--scenario NAME]

Headless Chromium uses the pages the way people do, the account signed up with a virtual passkey and the payer with an
injected wallet that signs with a fresh local key; each scenario's docstring says what it checks. Screenshots, the log
and the results go to the scratch folder, and nothing is sent to a real network.
"""

import sys

from browser_scenarios import BrowserScenarios
from flow_command import FlowCommand
from fork_stack import ForkStack
from playwright.async_api import async_playwright
import uvloop


class BrowserFlow:
    """One run: the stack, and one Chromium for every scenario."""

    def __init__(self) -> None:
        self.command = FlowCommand(flow_name="browser_flow", description=(__doc__ or "").splitlines()[0])

    async def run(self) -> int:
        """The process exit code."""
        options = self.command.parse_options()
        stack = ForkStack(options.scratch_folder, keep_stack=options.keep_stack)
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                scenarios = self.command.select_scenarios(
                    BrowserScenarios(stack, browser=browser).scenarios(), scenario_names=options.scenario_names
                )
                return await stack.run_scenarios(scenarios, browser=browser)
            finally:
                await browser.close()


if __name__ == "__main__":
    sys.exit(uvloop.run(BrowserFlow().run()))
