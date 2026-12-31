"""Mixed-network scenarios 9 and 10 (e2e/mixed_network_flow.py): an account turns one network off for itself, then the
operator switches it off for everyone and on again."""

from browser_pages import BrowserScenarioRun, GatewayPages
from eth_account import Account
from fork_stack import ForkStack
from json_documents import JSONDocuments
from network_choice import NetworkChoice, NetworkChoicePages
from network_page_scenarios import NetworkPageScenarios
from playwright.async_api import Browser, Page, expect

NETWORK_OFF_TITLE = "This network is turned off"
# As the watcher writes it (backend/app/payments/chains/heartbeat_service.py).
HEARTBEAT_KEY_PREFIX = "pay:watcher:v2:heartbeat:"


class NetworkSwitchScenarios:
    """Arbitrum goes and comes back while Polygon works on: nothing new is offered on a network that is off, what was
    made there stays readable, and nobody is asked to pay where nothing is watched."""

    def __init__(self, stack: ForkStack, *, browser: Browser, page_scenarios: NetworkPageScenarios) -> None:
        self.stack = stack
        self.browser = browser
        self.page_scenarios = page_scenarios
        self.checks = stack.checks
        self.api = stack.api
        self.public_base_url = stack.addresses.public_base_url
        self.polygon = stack.chains.polygon
        self.arbitrum = stack.chains.arbitrum
        self.pages = GatewayPages()
        self.choice = NetworkChoice(stack)
        self.choice_pages = NetworkChoicePages(stack)
        self.documents = JSONDocuments()

    async def scenario_account_turns_a_network_off_for_itself(self) -> dict[str, object]:
        """The switch in the Coins sheet: new links leave the network out, naming it is an error, the invoice made
        before still offers it, and the switch brings it back."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="account_network_off")
        earlier_invoice = await self.create_account_invoice()
        page = await run.open_phone_page(signed_in=True)
        await self.switch_arbitrum_in_the_coins_sheet(page, run=run, is_on=False)
        await page.goto(f"{self.public_base_url}/")
        await expect(page.locator("#create_button")).to_be_enabled(timeout=30_000)
        # With one network left there is none to choose.
        await expect(page.locator("#accepted_networks_summary")).to_have_count(0)
        invoice = await self.create_account_invoice()
        self.checks.require(
            {chain_key for chain_key, _ in self.choice.list_offered_pairs(invoice)} == {self.polygon.chain_key},
            message=f"offered with Arbitrum turned off: {self.choice.list_offered_pairs(invoice)}",
        )
        named_reply = await self.stack.http_client.post(
            f"{self.api.url}/invoices",
            headers=self.api.account_headers,
            json={
                "price": {"amount": "5", "currency": "USD"},
                "accepted_assets": {self.arbitrum.chain_key: ["USDC"]},
            },
        )
        self.checks.require(
            named_reply.status_code == 400 and named_reply.json()["detail"] == "chain_turned_off",
            message=f"an invoice on the network turned off: {named_reply.status_code} {named_reply.text}",
        )
        still_offered = self.choice.list_offered_pairs(await self.api.read_public_invoice(str(earlier_invoice["id"])))
        self.checks.require(
            self.arbitrum.chain_key in {chain_key for chain_key, _ in still_offered},
            message=f"the earlier invoice offers {still_offered}",
        )
        await self.switch_arbitrum_in_the_coins_sheet(page, run=run, is_on=True)
        await page.goto(f"{self.public_base_url}/")
        await self.choice_pages.expect_both_networks_offered(page)
        await page.context.close()
        run.check_no_page_errors()
        return {"earlier_invoice": earlier_invoice["id"], "invoice": invoice["id"], "screenshots": run.screenshot_paths}

    async def create_account_invoice(self, **fields: object) -> dict[str, object]:
        reply = await self.stack.http_client.post(
            f"{self.api.url}/invoices",
            headers=self.api.account_headers,
            json={"price": {"amount": "5", "currency": "USD"}, **fields},
        )
        self.checks.require(reply.status_code == 201, message=f"account invoice: {reply.status_code} {reply.text}")
        return reply.json()

    async def switch_arbitrum_in_the_coins_sheet(self, page: Page, *, run: BrowserScenarioRun, is_on: bool) -> None:
        await page.goto(f"{self.public_base_url}/settings")
        await page.click("#settings_accepted_coins_row")
        network_switch = page.locator(f"#settings_chain_switch_{self.arbitrum.chain_key}")
        await expect(network_switch).to_have_attribute("aria-checked", "false" if is_on else "true")
        await expect(page.get_by_test_id(f"settings_chain_status_{self.polygon.chain_key}")).to_have_text("Working")
        await run.take_screenshot(page, moment="coins_sheet")
        await network_switch.click()
        off_note = page.locator(f"#settings_chain_off_note_{self.arbitrum.chain_key}")
        await expect(off_note).to_have_count(0 if is_on else 1)
        await self.pages.check_open_sheets_fit_the_screen(page, what="the Coins sheet with a network switched")
        await run.take_screenshot(page, moment="coins_sheet_switched")
        await page.click("#settings_save_accepted_coins_button")
        await expect(page.get_by_role("dialog")).to_have_count(0)

    async def scenario_operator_switches_a_network_off_and_on(self) -> dict[str, object]:
        """Without Arbitrum in PAY_ENABLED_CHAINS: the paid invoice reads as before, the open one shows no address, a
        choice keeps its other network, a link with none left says so; with it again, the open invoice is payable at
        the same address. Before that, a network nobody reads for a while shows as trouble."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="operator_network_off")
        destination = Account.create().address
        only_arbitrum = {self.arbitrum.chain_key: ["USDC"]}
        both_networks = {self.polygon.chain_key: ["USDC"], self.arbitrum.chain_key: ["USDC"]}
        paid_invoice = await self.choice.create_public_invoice(destination=destination, accepted_assets=both_networks)
        await self.page_scenarios.pay_invoice_through_the_payer_page(
            run,
            chain=self.arbitrum,
            other_chain=self.polygon,
            payer=self.page_scenarios.arbitrum_payer,
            link_url=str(paid_invoice["url"]),
            destination=destination,
            slows_the_chain=False,
        )
        await self.stack.compose.forget_rate_limit_budgets()
        open_invoice = await self.create_account_invoice(accepted_assets=both_networks)
        choice_invoice = await self.choice.create_public_invoice(destination=destination, accepted_assets=both_networks)
        pick_reply = await self.choice.pick_pair(str(open_invoice["id"]), chain=self.arbitrum)
        self.checks.require(pick_reply.status_code == 200, message=f"pick: {pick_reply.status_code} {pick_reply.text}")
        deposit_address = str(pick_reply.json()["deposit_address"])
        link_reply = await self.stack.http_client.post(
            f"{self.api.url}/payment-links",
            headers=self.api.account_headers,
            json={"price": {"amount": "5", "currency": "USD"}, "accepted_assets": only_arbitrum, "quantity": 1},
        )
        self.checks.require(link_reply.status_code == 201, message=f"link: {link_reply.status_code} {link_reply.text}")
        await self.check_delayed_network_shows_as_trouble(run, open_invoice=open_invoice, choice_invoice=choice_invoice)

        await self.enable_chains(self.polygon.chain_key)
        try:
            self.checks.require(
                await self.read_chain_statuses() == {self.polygon.chain_key: "working"},
                message="the chain list with Arbitrum switched off",
            )
            page = await run.open_phone_page()
            await self.check_invoices_with_arbitrum_off(
                page, run=run, paid_invoice=paid_invoice, open_invoice=open_invoice, choice_invoice=choice_invoice
            )
            await page.goto(f"{self.public_base_url}/l/{link_reply.json()['id']}")
            await expect(page.get_by_test_id("payment_link_status")).to_have_text(NETWORK_OFF_TITLE, timeout=30_000)
            await run.take_screenshot(page, moment="link_network_off")
            await page.context.close()
            await self.check_account_pages_with_arbitrum_off(run)
        finally:
            await self.enable_chains(f"{self.polygon.chain_key},{self.arbitrum.chain_key}")
        back = await self.api.read_public_invoice(str(open_invoice["id"]))
        self.checks.require(
            back["is_network_off"] is False and back["deposit_address"] == deposit_address,
            message=f"the open invoice once Arbitrum is back: {back}",
        )
        run.check_no_page_errors()
        return {"paid_invoice": paid_invoice["id"], "open_invoice": open_invoice["id"],
                "choice_invoice": choice_invoice["id"], "screenshots": run.screenshot_paths}  # fmt: skip

    async def check_delayed_network_shows_as_trouble(
        self, run: BrowserScenarioRun, *, open_invoice: dict[str, object], choice_invoice: dict[str, object]
    ) -> None:
        """Arbitrum's heartbeat is dropped instead of waiting two minutes for it to age, and the watcher stands still so
        it writes no new one. The payer reads it before the pick, which is final, and on the send screen."""
        await self.stack.watcher.stop()
        try:
            await self.stack.compose.run(
                "exec", "-T", "redis", "redis-cli", "DEL", f"{HEARTBEAT_KEY_PREFIX}{self.arbitrum.chain_key}"
            )
            self.checks.require(
                await self.read_chain_statuses()
                == {self.polygon.chain_key: "working", self.arbitrum.chain_key: "delayed"},
                message="the chain list without Arbitrum's heartbeat",
            )
            page = await run.open_phone_page()
            delayed_alert = page.get_by_test_id("invoice_network_delayed_alert")
            await page.goto(str(choice_invoice["url"]))
            await self.choice_pages.pick_row_and_check_forward_button(page, chain=self.arbitrum, asset_symbol="USDC")
            await expect(delayed_alert).to_contain_text(f"{self.arbitrum.display_name} is having trouble right now")
            await self.choice_pages.check_phone_page_fits(page, description="the choice of a delayed network")
            await run.take_screenshot(page, moment="choice_network_delayed")
            await self.choice_pages.pick_row_and_check_forward_button(page, chain=self.polygon, asset_symbol="USDC")
            await expect(delayed_alert).to_have_count(0)
            await page.goto(str(open_invoice["url"]))
            await self.choice_pages.commit_pick_and_read_deposit(page)
            await expect(delayed_alert).to_be_visible()
            await self.choice_pages.check_phone_page_fits(page, description="the send screen of a delayed network")
            await run.take_screenshot(page, moment="payer_network_delayed")
            await page.context.close()
            page = await run.open_phone_page(signed_in=True)
            await page.goto(f"{self.public_base_url}/settings")
            await page.click("#settings_accepted_coins_row")
            await expect(page.get_by_test_id(f"settings_chain_status_{self.arbitrum.chain_key}")).to_have_text(
                "Having trouble"
            )
            await run.take_screenshot(page, moment="coins_sheet_network_delayed")
            await page.context.close()
        finally:
            await self.stack.watcher.start()

    async def check_invoices_with_arbitrum_off(
        self,
        page: Page,
        *,
        run: BrowserScenarioRun,
        paid_invoice: dict[str, object],
        open_invoice: dict[str, object],
        choice_invoice: dict[str, object],
    ) -> None:
        paid = await self.api.read_public_invoice(str(paid_invoice["id"]))
        self.checks.require(
            paid["status"] == "paid"
            and paid["is_network_off"] is True
            and self.documents.read_value(paid, "chain", "name") == self.arbitrum.display_name,
            message=f"the paid invoice on the network switched off: {paid}",
        )
        await page.goto(str(paid_invoice["url"]))
        await self.pages.wait_for_status(page, title="Paid", timeout_milliseconds=30_000)
        await run.take_screenshot(page, moment="paid_invoice_network_off")

        still_open = await self.api.read_public_invoice(str(open_invoice["id"]))
        self.checks.require(
            still_open["is_network_off"] is True
            and still_open["deposit_address"] is None
            and still_open["payment_uri"] is None,
            message=f"the open invoice on the network switched off: {still_open}",
        )
        qr_reply = await self.stack.http_client.get(f"{self.api.url}/public/invoices/{open_invoice['id']}/qr.svg")
        self.checks.require(
            qr_reply.status_code == 400 and qr_reply.json()["detail"] == "chain_not_enabled",
            message=f"its QR: {qr_reply.status_code}",
        )
        await page.goto(str(open_invoice["url"]))
        await self.pages.wait_for_status(page, title=NETWORK_OFF_TITLE, timeout_milliseconds=30_000)
        self.checks.require(
            await page.get_by_test_id("invoice_deposit_address").count() == 0
            and await page.get_by_test_id("invoice_qr").count() == 0,
            message="the page asks for a payment on a network switched off",
        )
        await self.choice_pages.check_phone_page_fits(page, description="the open invoice of a network switched off")
        await run.take_screenshot(page, moment="open_invoice_network_off")

        await page.goto(str(choice_invoice["url"]))
        await self.pages.wait_for_status(page, title="Choose how to pay", timeout_milliseconds=30_000)
        rows = await self.choice_pages.list_coin_rows(page)
        self.checks.require(
            rows == ["coin_option_USDC"],
            message=f"the choice's rows with Arbitrum off {rows}",
        )

    async def check_account_pages_with_arbitrum_off(self, run: BrowserScenarioRun) -> None:
        """The Coins sheet lists Polygon alone, and /activity loads with the invoices of the network that is gone."""
        page = await run.open_phone_page(signed_in=True)
        await page.goto(f"{self.public_base_url}/settings")
        await page.click("#settings_accepted_coins_row")
        await expect(page.locator(f"#settings_chain_section_{self.polygon.chain_key}")).to_be_visible()
        await expect(page.locator(f"#settings_chain_section_{self.arbitrum.chain_key}")).to_have_count(0)
        await page.goto(f"{self.public_base_url}/activity")
        await expect(page.get_by_text("Network switched off").first).to_be_visible(timeout=30_000)
        await run.take_screenshot(page, moment="activity_network_off")
        await page.get_by_test_id("invoice_row").filter(has_text="Network switched off").first.click()
        await expect(page.get_by_test_id("invoice_network_off_line")).to_be_visible()
        await expect(page.locator("#share_invoice_link_button")).to_have_count(0)
        await expect(page.locator("#cancel_invoice_button")).to_have_count(0)
        await self.pages.check_open_sheets_fit_the_screen(page, what="the invoice of a network switched off")
        await run.take_screenshot(page, moment="activity_invoice_network_off")
        await page.context.close()

    async def enable_chains(self, chain_keys: str) -> None:
        """The API and the watcher made anew with these networks, both healthy again."""
        self.stack.environment.write_setting("PAY_ENABLED_CHAINS", value=chain_keys)
        await self.stack.compose.run("up", "-d", "--no-deps", "--force-recreate", "--wait", "api", "watcher")

    async def read_chain_statuses(self) -> dict[str, object]:
        reply = await self.stack.http_client.get(f"{self.api.url}/chains")
        return {str(chain["id"]): chain["status"] for chain in self.documents.read_objects(reply.json(), "items")}
