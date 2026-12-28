"""Mixed-network scenarios 6 and 7 (e2e/mixed_network_flow.py): the signed-in maker chooses networks on `/`."""

from decimal import Decimal
import re

from browser_scenario_run import BrowserScenarioRun
from eth_account import Account
from flow_command import Scenarios
from fork_stack import ForkStack
from gateway_pages import GatewayPages
from json_documents import JsonDocuments
from network_choice import NetworkChoice
from network_choice_pages import NetworkChoicePages
from playwright.async_api import Browser, Locator, Page, expect

COIN_TOGGLE_PREFIX = "accepted_coin_toggle_"


class NetworkMakerScenarios:
    """The coins ticked per network, and a coin-priced link's one network, are what the invoice offers."""

    def __init__(self, stack: ForkStack, *, browser: Browser) -> None:
        self.stack = stack
        self.browser = browser
        self.checks = stack.checks
        self.api = stack.api
        self.public_base_url = stack.addresses.public_base_url
        self.polygon = stack.chains.polygon
        self.arbitrum = stack.chains.arbitrum
        self.pages = GatewayPages()
        self.choice = NetworkChoice(stack)
        self.choice_pages = NetworkChoicePages(stack)
        self.documents = JsonDocuments()

    def scenarios(self) -> Scenarios:
        return {
            "scenario_maker_ticks_coins_per_network_and_they_are_saved_exactly": (
                self.scenario_maker_ticks_coins_per_network_and_they_are_saved_exactly
            ),
            "scenario_coin_priced_usdc_maker_leaves_two_networks_then_switches_to_arbitrum": (
                self.scenario_coin_priced_usdc_maker_leaves_two_networks_then_switches_to_arbitrum
            ),
        }

    async def scenario_maker_ticks_coins_per_network_and_they_are_saved_exactly(self) -> dict[str, object]:
        """6. The signed-in maker's per-network ticks."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="maker_ticks")
        wanted = {self.polygon.chain_key: ["USDC", "USDC.e"], self.arbitrum.chain_key: ["ETH", "USDT"]}
        destination = Account.create().address
        account_page = await run.open_account_page()
        await account_page.goto(f"{self.public_base_url}/")
        await expect(account_page.locator("#account_sheet_trigger")).to_have_text(re.compile(r"^@"))
        await expect(account_page.locator("#create_button")).to_be_enabled()
        await self.choice_pages.expect_both_networks_offered(account_page)
        await self.tick_coins_per_network_in_the_accept_sheet(account_page, wanted_by_chain=wanted)
        expected_networks_summary = (
            f"{self.polygon.display_name}: USDC, USDC.e · {self.arbitrum.display_name}: ETH, USDT"
        )
        await expect(account_page.locator("#accepted_coins_summary")).to_have_text("USDC, USDC.e, ETH, USDT")
        await expect(account_page.locator("#accepted_networks_summary")).to_have_text(expected_networks_summary)
        await run.take_screenshot(account_page, moment="maker_ticks_set")
        await account_page.click("#change_receiver_address_button")
        await account_page.fill("#receiver_address_input", destination)
        await account_page.click("#create_button")
        link_url = await run.read_link_from_share_overlay(account_page, who="maker")
        await self.pages.close_share_overlay_and_check_payer_preview(account_page)
        invoice_id = self.pages.read_invoice_id(link_url)
        invoice = await self.api.read_invoice(invoice_id)
        expected_pairs = [
            (self.polygon.chain_key, "USDC"),
            (self.polygon.chain_key, "USDC.e"),
            (self.arbitrum.chain_key, "ETH"),
            (self.arbitrum.chain_key, "USDT"),
        ]
        self.checks.require(
            sorted(self.choice.list_offered_pairs(invoice)) == sorted(expected_pairs),
            message=f"offered {self.choice.list_offered_pairs(invoice)}",
        )
        session = (
            await self.stack.http_client.get(f"{self.api.url}/sessions/current", headers=self.api.account_headers)
        ).json()
        saved_assets = {
            chain_key: chain_settings["accepted_assets"]
            for chain_key, chain_settings in session["chain_settings"].items()
        }
        self.checks.require(saved_assets == wanted, message=f"saved coins {saved_assets}")
        # A new visit to `/` starts from what was saved.
        await account_page.goto(f"{self.public_base_url}/")
        await expect(account_page.locator("#accepted_coins_summary")).to_have_text(
            "USDC, USDC.e, ETH, USDT", timeout=30_000
        )
        await expect(account_page.locator("#accepted_networks_summary")).to_have_text(expected_networks_summary)
        await run.take_screenshot(account_page, moment="maker_ticks_after_reload")
        await account_page.context.close()
        payer_page = await run.open_phone_page()
        await payer_page.goto(link_url)
        await self.pages.wait_for_status(payer_page, title="Choose how to pay", timeout_milliseconds=30_000)
        row_keys = await self.choice_pages.list_coin_rows(payer_page)
        self.checks.require(
            sorted(row_keys) == sorted(f"coin_option_{symbol}_{chain_key}" for chain_key, symbol in expected_pairs),
            message=f"the payer's rows {row_keys}",
        )
        await self.choice_pages.check_phone_page_fits(payer_page, description="the maker's four-row choice")
        await run.take_screenshot(payer_page, moment="maker_ticks_payer_rows")
        await payer_page.context.close()
        run.check_no_page_errors()
        return {"invoice_id": invoice_id, "saved_assets_by_chain": saved_assets,
                "offered_pairs": self.choice.list_offered_pairs(invoice), "screenshots": run.screenshot_paths}  # fmt: skip

    async def scenario_coin_priced_usdc_maker_leaves_two_networks_then_switches_to_arbitrum(self) -> dict[str, object]:
        """7. Currency USDC takes the maker to one network; the maker moves it to Arbitrum and creates."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="coin_priced_switch")
        account_page = await run.open_account_page()
        await account_page.goto(f"{self.public_base_url}/")
        await expect(account_page.locator("#account_sheet_trigger")).to_have_text(re.compile(r"^@"))
        await expect(account_page.locator("#create_button")).to_be_enabled()
        await self.choice_pages.expect_both_networks_offered(account_page)
        await run.take_screenshot(account_page, moment="coin_priced_two_networks")
        await account_page.click("#invoice_options_button")
        await account_page.click("#currency_select")
        await account_page.get_by_role("option", name="USDC", exact=True).click()
        await account_page.click("#invoice_options_done_button")
        await expect(account_page.locator("#invoice_options_sheet")).to_have_count(0)
        # The coin-priced link names one network: the first that lists USDC.
        await expect(account_page.locator("#accepted_networks_summary")).to_have_text(f"on {self.polygon.display_name}")
        await expect(account_page.locator("#accepted_coins_summary")).to_have_text("USDC")
        await run.take_screenshot(account_page, moment="coin_priced_one_network")
        await account_page.click("#accepted_coins_button")
        polygon_toggle = account_page.get_by_test_id(f"accepted_network_toggle_{self.polygon.chain_key}")
        arbitrum_toggle = account_page.get_by_test_id(f"accepted_network_toggle_{self.arbitrum.chain_key}")
        await expect(polygon_toggle).to_have_attribute("aria-pressed", "true")
        await expect(arbitrum_toggle).to_have_attribute("aria-pressed", "false")
        await arbitrum_toggle.click()
        await expect(arbitrum_toggle).to_have_attribute("aria-pressed", "true")
        await expect(polygon_toggle).to_have_attribute("aria-pressed", "false")
        await account_page.click("#accepted_coins_done_button")
        await expect(account_page.locator("#accepted_networks_summary")).to_have_text(
            f"on {self.arbitrum.display_name}"
        )
        await expect(account_page.locator("#accepted_coins_summary")).to_have_text("USDC")
        await account_page.fill("#amount_input", "5")
        await run.take_screenshot(account_page, moment="coin_priced_arbitrum")
        await account_page.click("#create_button")
        link_url = await run.read_link_from_share_overlay(account_page, who="maker")
        invoice_id = self.pages.read_invoice_id(link_url)
        invoice = await self.api.read_invoice(invoice_id)
        self.checks.require(
            self.documents.read_value(invoice, "chain", "id") == self.arbitrum.chain_key,
            message=f"coin-priced invoice chain {invoice['chain']}",
        )
        self.checks.require(
            self.documents.read_value(invoice, "asset", "symbol") == "USDC",
            message=f"coin-priced invoice asset {invoice['asset']}",
        )
        self.checks.require(
            invoice["price"] == {"amount": "5", "currency": "USDC"},
            message=f"coin-priced invoice price {invoice['price']}",
        )
        # A coin-priced invoice may ask its amount only once the payer's tap starts the quote.
        self.checks.require(
            invoice["amount_due"] is None or Decimal(str(invoice["amount_due"])) == 5,
            message=f"coin-priced amount {invoice['amount_due']}",
        )
        self.checks.require(
            (await self.choice.read_invoice_row(invoice_id))["chain_key"] == self.arbitrum.chain_key,
            message="coin-priced stored chain",
        )
        await account_page.context.close()
        run.check_no_page_errors()
        return {"invoice_id": invoice_id, "chain": self.arbitrum.chain_key, "status": invoice["status"],
                "screenshots": run.screenshot_paths}  # fmt: skip

    async def tick_coins_per_network_in_the_accept_sheet(
        self, account_page: Page, *, wanted_by_chain: dict[str, list[str]]
    ) -> None:
        """Each network's coins ticked exactly as given: wanted ones first, then the rest off (one coin always
        stays)."""
        await account_page.click("#accepted_coins_button")
        await expect(account_page.locator("#accepted_coins_sheet")).to_be_visible()
        for wanted in (True, False):
            for chain_key, wanted_symbols in wanted_by_chain.items():
                for coin_toggle in await self.list_coin_toggles(account_page, chain_key=chain_key):
                    symbol = await self.read_toggle_symbol(coin_toggle, chain_key=chain_key)
                    is_pressed = await coin_toggle.get_attribute("aria-pressed") == "true"
                    if (symbol in wanted_symbols) == wanted and is_pressed != wanted:
                        await coin_toggle.click()
        for chain_key, wanted_symbols in wanted_by_chain.items():
            ticked = [
                await self.read_toggle_symbol(coin_toggle, chain_key=chain_key)
                for coin_toggle in await self.list_coin_toggles(account_page, chain_key=chain_key)
                if await coin_toggle.get_attribute("aria-pressed") == "true"
            ]
            self.checks.require(
                sorted(ticked) == sorted(wanted_symbols),
                message=f"{chain_key} ticked {ticked}, wanted {wanted_symbols}",
            )
        await account_page.click("#accepted_coins_done_button")
        await expect(account_page.locator("#accepted_coins_sheet")).to_have_count(0)

    async def list_coin_toggles(self, account_page: Page, *, chain_key: str) -> list[Locator]:
        return await account_page.locator(f'[data-testid^="{COIN_TOGGLE_PREFIX}"][data-testid$="_{chain_key}"]').all()

    async def read_toggle_symbol(self, coin_toggle: Locator, *, chain_key: str) -> str:
        test_id = str(await coin_toggle.get_attribute("data-testid"))
        return test_id.removeprefix(COIN_TOGGLE_PREFIX).removesuffix(f"_{chain_key}")
