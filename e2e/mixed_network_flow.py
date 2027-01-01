"""Mixed-network end-to-end run on two anvil forks, Polygon and Arbitrum One, by hand when the network choice changes.

    PAY_E2E_FORK_CHAIN=mixed uv run --project backend python e2e/mixed_network_flow.py \
        [--scratch-folder DIR] [--keep-stack] [--scenario NAME]

Both networks read live prices over public endpoints, so the quotes are real and move. Payers are fresh local keys, the
pages run at 390 px, and nothing is sent to a real network.
"""

import sys

from playwright.async_api import Browser
from scenarios.network_page_scenarios import NetworkPageScenarios
from scenarios.network_quote_scenarios import NetworkQuoteScenarios
from scenarios.network_switch_scenarios import NetworkSwitchScenarios
from stack.flow_command import FlowCommand, Scenarios
from stack.fork_stack import ForkStack
import uvloop


class MixedNetworkScenarios:
    """This flow's scenarios in the order they run: the API's first, then the browser's, in one Chromium."""

    def __init__(self, stack: ForkStack, *, browser: Browser) -> None:
        # All made before the stack starts: each registers its payers, which the start gives the native coin.
        self.quotes = NetworkQuoteScenarios(stack)
        self.pages = NetworkPageScenarios(stack, browser=browser)
        self.switches = NetworkSwitchScenarios(stack, browser=browser, page_scenarios=self.pages)

    def scenarios(self) -> Scenarios:
        in_order = [
            self.quotes.scenario_estimates_follow_the_stored_first_chain_and_each_networks_own_feed,
            self.quotes.scenario_each_network_takes_its_own_window_and_shortfall,
            self.pages.scenario_quantity_one_link_races_two_networks_and_frees_the_slot_after_expiry,
            self.pages.scenario_visitor_invoice_paid_in_arbitrum_usdc_and_swept,
            self.pages.scenario_visitor_invoice_paid_in_polygon_usdc_and_swept,
            self.pages.scenario_pair_is_one_way_and_a_racing_second_pick_fails,
            self.pages.scenario_maker_ticks_coins_per_network_and_they_are_saved_exactly,
            self.pages.scenario_coin_priced_usdc_maker_leaves_two_networks_then_switches_to_arbitrum,
            self.switches.scenario_account_turns_a_network_off_for_itself,
            self.switches.scenario_operator_switches_a_network_off_and_on,
        ]
        return {scenario.__name__: scenario for scenario in in_order}


if __name__ == "__main__":
    command = FlowCommand(
        flow_name="mixed_network_flow",
        description=(
            "Mixed-network end-to-end run on two anvil forks, Polygon and Arbitrum One, by hand when "
            "the network choice changes."
        ),
    )
    options = command.parse_options()
    if (stack := ForkStack(options.scratch_folder, keep_stack=options.keep_stack)).chains.selection != "mixed":
        command.parser.error("run with PAY_E2E_FORK_CHAIN=mixed: this run needs both forks")
    sys.exit(
        uvloop.run(
            stack.run_browser_scenarios(
                lambda browser: command.select_scenarios(
                    MixedNetworkScenarios(stack, browser=browser).scenarios(), scenario_names=options.scenario_names
                )
            )
        )
    )
