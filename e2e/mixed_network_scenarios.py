"""The mixed-network flow's scenarios in the order they run."""

from flow_command import Scenarios
from fork_stack import ForkStack
from network_maker_scenarios import NetworkMakerScenarios
from network_payment_scenarios import NetworkPaymentScenarios
from network_quote_scenarios import NetworkQuoteScenarios
from network_race_scenarios import NetworkRaceScenarios
from playwright.async_api import Browser


class MixedNetworkScenarios:
    """This flow's scenarios: the API's first, then the browser's, in one Chromium."""

    def __init__(self, stack: ForkStack, *, browser: Browser) -> None:
        self.stack = stack
        self.quotes = NetworkQuoteScenarios(stack)
        self.races = NetworkRaceScenarios(stack, browser=browser)
        self.payments = NetworkPaymentScenarios(stack, browser=browser)
        self.makers = NetworkMakerScenarios(stack, browser=browser)

    def scenarios(self) -> Scenarios:
        return {
            **self.quotes.scenarios(),
            "scenario_quantity_one_link_races_two_networks_and_frees_the_slot_after_expiry": (
                self.races.scenario_quantity_one_link_races_two_networks_and_frees_the_slot_after_expiry
            ),
            **self.payments.scenarios(),
            "scenario_pair_is_one_way_and_a_racing_second_pick_is_refused": (
                self.races.scenario_pair_is_one_way_and_a_racing_second_pick_is_refused
            ),
            **self.makers.scenarios(),
        }
