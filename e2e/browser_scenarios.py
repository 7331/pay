"""The browser flow's scenarios in the order they run."""

from flow_command import Scenarios
from fork_stack import ForkStack
from payment_check_scenarios import PaymentCheckScenarios
from playwright.async_api import Browser
from quantity_link_page_scenarios import QuantityLinkPageScenarios
from refund_page_scenarios import RefundPageScenarios
from settings_page_scenarios import SettingsPageScenarios
from wallet_payment_scenarios import WalletPaymentScenarios
from watcher_silence_scenarios import WatcherSilenceScenarios
from wrong_coin_page_scenarios import WrongCoinPageScenarios


class BrowserScenarios:
    """This flow's scenarios, in one Chromium."""

    def __init__(self, stack: ForkStack, *, browser: Browser) -> None:
        self.stack = stack
        self.wallet_payments = WalletPaymentScenarios(stack, browser=browser)
        self.refunds = RefundPageScenarios(stack, browser=browser)
        self.quantity_links = QuantityLinkPageScenarios(stack, browser=browser)
        self.wrong_coins = WrongCoinPageScenarios(stack, browser=browser)
        self.payment_checks = PaymentCheckScenarios(stack, browser=browser)
        self.settings_page = SettingsPageScenarios(stack, browser=browser)
        self.watcher_silence = WatcherSilenceScenarios(stack)

    def scenarios(self) -> Scenarios:
        return {
            **self.wallet_payments.scenarios(),
            **self.refunds.scenarios(),
            **self.quantity_links.scenarios(),
            **self.wrong_coins.scenarios(),
            **self.payment_checks.scenarios(),
            **self.settings_page.scenarios(),
            # Last: it stops the watcher for about three minutes.
            **self.watcher_silence.scenarios(),
        }
