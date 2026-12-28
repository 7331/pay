"""Browser end-to-end run on an anvil fork of Polygon mainnet, by hand when a page or the flow behind it changes.

    uv run --project backend python e2e/browser_flow.py [--scratch-folder DIR] [--keep-stack] [--scenario NAME]

Headless Chromium uses the pages the way people do, the account signed up with a virtual passkey and the payer with an
injected wallet that signs with a fresh local key; each scenario's docstring says what it checks. Screenshots, the log
and the results go to the scratch folder, and nothing is sent to a real network.
"""

import asyncio
import sys
import time

from flow_command import FlowCommand, Scenarios
from fork_stack import ForkStack
from payer_page_scenarios import PayerPageScenarios
from playwright.async_api import Browser
from quantity_link_page_scenarios import QuantityLinkPageScenarios
from refund_page_scenarios import RefundPageScenarios
from settings_page_scenarios import SettingsPageScenarios
import uvloop

# The API alerts after 120 s without a tick and checks once a minute: about three minutes, with slack.
WATCHER_SILENT_ALERT_TIMEOUT_SECONDS = 330


class BrowserScenarios:
    """This flow's scenarios in the order they run, in one Chromium."""

    def __init__(self, stack: ForkStack, *, browser: Browser) -> None:
        # All made before the stack starts: each registers its payers, which the start gives the native coin.
        self.payer_page = PayerPageScenarios(stack, browser=browser)
        self.refund_page = RefundPageScenarios(stack, browser=browser)
        self.quantity_link_page = QuantityLinkPageScenarios(stack, browser=browser)
        self.settings_page = SettingsPageScenarios(stack, browser=browser)
        self.stack = stack
        self.checks = stack.checks

    def scenarios(self) -> Scenarios:
        in_order = [
            self.payer_page.scenario_account_form_usdc_paid_with_browser_wallet,
            self.payer_page.scenario_eur_invoice_underpaid_then_wallet_top_up,
            self.refund_page.scenario_overpaid_refunded_by_itself,
            self.refund_page.scenario_underpaid_refund_requested_on_page_after_the_window,
            self.quantity_link_page.scenario_quantity_link_two_payers_then_sold_out,
            self.refund_page.scenario_wrong_coin_shown_and_sent_back,
            self.payer_page.scenario_i_paid_checks_the_chain,
            self.payer_page.scenario_send_lock_survives_a_reload,
            self.settings_page.scenario_settings_per_chain_defaults_and_sheet_widths,
            # Last: it stops the watcher for about three minutes.
            self.scenario_watcher_silence_alerts_the_operator,
        ]
        return {scenario.__name__: scenario for scenario in in_order}

    async def scenario_watcher_silence_alerts_the_operator(self) -> dict[str, object]:
        """With the watcher stopped, the API records one ``watcher_not_ticking`` operator alert on the operator's
        account (what its /activity streams); the watcher then starts again."""
        # An earlier scenario's watcher pause may already have raised it, and then this stop counts as the same problem.
        earlier_alert_count = await self.count_silence_alerts()
        self.checks.require(
            earlier_alert_count == 0,
            message=f"{earlier_alert_count} watcher_not_ticking alerts before the watcher stopped",
        )
        started = time.monotonic()
        await self.stack.watcher.stop()
        try:
            while await self.count_silence_alerts() == 0:
                self.checks.require(
                    time.monotonic() - started < WATCHER_SILENT_ALERT_TIMEOUT_SECONDS,
                    message="no watcher_not_ticking alert",
                )
                await asyncio.sleep(2)
        finally:
            await self.stack.compose.run("up", "-d", "--wait", "watcher")
        alert_count = await self.count_silence_alerts()
        self.checks.require(alert_count == 1, message=f"{alert_count} watcher_not_ticking alerts recorded, not 1")
        alert_seconds = f"{time.monotonic() - started:.0f}"
        self.stack.log.write("watcher_not_ticking_alert_recorded", seconds=alert_seconds)
        return {"alert_seconds": alert_seconds}

    async def count_silence_alerts(self) -> int:
        """The API's own alert, the only one a stopped watcher cannot raise."""
        return await self.stack.database.count_operator_alerts(kind="watcher_not_ticking")


if __name__ == "__main__":
    command = FlowCommand(
        flow_name="browser_flow",
        description=(
            "Browser end-to-end run on an anvil fork of Polygon mainnet, by hand when a page or the "
            "flow behind it changes."
        ),
    )
    options = command.parse_options()
    stack = ForkStack(options.scratch_folder, keep_stack=options.keep_stack)
    sys.exit(
        uvloop.run(
            stack.run_browser_scenarios(
                lambda browser: command.select_scenarios(
                    BrowserScenarios(stack, browser=browser).scenarios(), scenario_names=options.scenario_names
                )
            )
        )
    )
