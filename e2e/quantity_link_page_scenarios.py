"""Browser scenario 5 (e2e/browser_flow.py): a quantity link from the form that makes it to the page that says it is
sold out or closed."""

from browser_scenario_run import BrowserScenarioRun
from flow_command import Scenarios
from fork_stack import ForkStack
from front_page_form import AccountFormEntry, FrontPageForm
from gateway_pages import GatewayPages
import httpx
from injected_browser_wallet import InjectedBrowserWallet
from json_documents import JSONDocuments
from payer_page_steps import PayerPageSteps
from playwright.async_api import Browser, expect
from scenario_invoices import ScenarioInvoices


class QuantityLinkPageScenarios:
    """One link, several payers, never more of them than its slots."""

    def __init__(self, stack: ForkStack, *, browser: Browser) -> None:
        self.stack = stack
        self.browser = browser
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.native_symbol = self.network.native_symbol
        self.api = stack.api
        self.database = stack.database
        self.public_base_url = stack.addresses.public_base_url
        self.pages = GatewayPages()
        self.documents = JSONDocuments()
        self.invoices = ScenarioInvoices(stack)
        # Made here, so the stack's warm-up gives each the native coin (ForkStack.warm_fork_state).
        self.usdc_payer = stack.accounts.create()
        self.pol_payer = stack.accounts.create()

    def scenarios(self) -> Scenarios:
        return {"scenario_quantity_link_two_payers_then_sold_out": self.scenario_quantity_link_two_payers_then_sold_out}

    async def scenario_quantity_link_two_payers_then_sold_out(self) -> dict[str, object]:
        """5. The account makes a quantity-2 link on /; payer A picks USDC and pays from the wallet, payer B picks POL
        and pays; a third payer sees "Sold out" and the API refuses 400 `sold_out`; /activity's Links tab says "Sold 2
        of 2" with both payers. Race: on a quantity-1 link two slot requests at once get exactly one invoice and one
        400; the page says "All taken for now"; the account closes that link from /activity and the page says "Link
        closed"."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="quantity_link")
        steps = PayerPageSteps(run)
        await self.chain.fund_with_usdc(self.usdc_payer.address, base_units=20 * self.network.usdc_base_units)
        destination = self.stack.accounts.create().address
        destination_pol_before = await self.chain.read_native_balance(destination)
        note = "Browser e2e: sticker pack, 2 for sale"

        # The maker: / with "How many payers" 2 lands on /l/... under the share overlay; the maker's own tap cannot buy.
        account_page = await run.open_account_page()
        await FrontPageForm(run).fill_as_account(
            account_page,
            entry=AccountFormEntry(
                currency="USD",
                amount="2",
                assets=[self.native_symbol, "USDC"],
                destination_address=destination,
                note=note,
                quantity=2,
            ),
        )
        await expect(account_page.locator("#create_button")).to_have_text("Create link for 2")
        await account_page.click("#create_button")
        link_url = await run.read_link_from_share_overlay(account_page, who="account", link_path_pattern=r"/l/lnk_")
        await self.pages.close_share_overlay_and_check_payer_preview(account_page)
        await account_page.get_by_test_id("coin_option_USDC").click()
        await expect(account_page.locator("#pay_with_coin_button")).to_be_disabled()
        await account_page.context.close()
        payment_link_id = link_url.rsplit("/", 1)[-1]
        payment_link = await self.read_payment_link(payment_link_id)
        self.checks.require(
            payment_link["quantity"] == 2 and payment_link["slots_left"] == 2, message=f"new link {payment_link}"
        )
        self.checks.require(
            payment_link["destination_address"] == destination,
            message=f"link destination {payment_link['destination_address']}",
        )
        self.checks.require(payment_link["status"] == "open", message=f"new link status {payment_link['status']}")

        # Payer A: USDC from the wallet button.
        usdc_wallet = InjectedBrowserWallet(self.chain, account=self.usdc_payer)
        usdc_payer_page = await steps.open_page(usdc_wallet)
        await usdc_payer_page.goto(link_url)
        await expect(usdc_payer_page.get_by_test_id("payment_link_slots_left")).to_have_text(
            "2 of 2 left", timeout=30_000
        )
        await expect(usdc_payer_page.get_by_test_id("payment_link_note")).to_have_text(note)
        self.checks.require(
            await usdc_payer_page.locator("#payer_preview_bar").count() == 0,
            message="a payer sees the maker's preview bar",
        )
        self.checks.require(
            not await self.pages.scrolls_sideways(usdc_payer_page), message="the link page scrolls sideways at 390 px"
        )
        await run.take_screenshot(usdc_payer_page, moment="payer_link_open")
        usdc_invoice_id = await steps.take_slot_on_link_page(usdc_payer_page, link_url=link_url, asset_symbol="USDC")
        await usdc_payer_page.click("#pay_with_wallet_button")
        await self.pages.wait_for_status(usdc_payer_page, title="Paid")
        # Back on the link: the payer's own invoice again, not a second slot.
        await usdc_payer_page.go_back()
        await expect(usdc_payer_page.get_by_test_id("payment_link_status")).to_have_text(
            "You started paying", timeout=30_000
        )
        await expect(usdc_payer_page.locator("#payment_link_continue_button")).to_be_visible()
        await usdc_payer_page.context.close()

        # Payer B: POL, one slot left.
        pol_wallet = InjectedBrowserWallet(self.chain, account=self.pol_payer)
        pol_payer_page = await steps.open_page(pol_wallet)
        await pol_payer_page.goto(link_url)
        await expect(pol_payer_page.get_by_test_id("payment_link_slots_left")).to_have_text(
            "1 of 2 left", timeout=30_000
        )
        await pol_payer_page.get_by_test_id("coin_option_POL").click()
        await run.take_screenshot(pol_payer_page, moment="payer_link_coin_picked")
        pol_invoice_id = await steps.take_slot_on_link_page(
            pol_payer_page, link_url=link_url, asset_symbol=self.native_symbol
        )
        await pol_payer_page.click("#pay_with_wallet_button")
        await self.pages.wait_for_status(pol_payer_page, title="Paid")
        await pol_payer_page.context.close()

        usdc_invoice, usdc_events = await self.invoices.wait_for_paid_and_swept(
            usdc_invoice_id, expected_event_types={"invoice.paid", "invoice.swept"}
        )
        pol_invoice, pol_events = await self.invoices.wait_for_paid_and_swept(
            pol_invoice_id, expected_event_types={"invoice.paid", "invoice.swept"}
        )
        for payer_invoice in (usdc_invoice, pol_invoice):
            self.checks.require(
                payer_invoice["payment_link_id"] == payment_link_id,
                message=f"invoice link {payer_invoice['payment_link_id']}",
            )
            self.checks.require(
                payer_invoice["status"] == "paid", message=f"payer invoice status {payer_invoice['status']}"
            )
            self.checks.require(
                self.documents.read_value(payer_invoice, "price", "amount") == "2.00",
                message=f"payer invoice price {payer_invoice['price']}",
            )
        destination_usdc = await self.chain.read_usdc_balance(destination)
        destination_pol = await self.chain.read_native_balance(destination) - destination_pol_before
        self.checks.require(
            destination_usdc == self.chain.to_base_units(str(usdc_invoice["amount_due"]), decimals=6),
            message=f"destination holds {destination_usdc} USDC base units",
        )
        self.checks.require(
            destination_pol == self.chain.to_base_units(str(pol_invoice["amount_due"]), decimals=18),
            message=f"destination got {destination_pol} wei",
        )
        await self.check_link_sold_out(
            run,
            link_url=link_url,
            payment_link_id=payment_link_id,
            paid_invoice_ids={usdc_invoice_id, pol_invoice_id},
        )
        race_link_id, race_statuses = await self.check_race_for_the_last_slot(run, destination=destination)
        run.check_no_page_errors()
        return {"payment_link_id": payment_link_id, "invoices": [usdc_invoice_id, pol_invoice_id],
                "usdc_events": usdc_events, "pol_events": pol_events, "destination_usdc_base_units": destination_usdc,
                "destination_pol_wei": destination_pol, "race_link_id": race_link_id, "race_statuses": race_statuses,
                "screenshots": run.screenshot_paths}  # fmt: skip

    async def check_link_sold_out(
        self, run: BrowserScenarioRun, *, link_url: str, payment_link_id: str, paid_invoice_ids: set[str]
    ) -> None:
        """What a third payer and the account see once both slots are paid."""
        # A third payer: sold out, on the page and from the API.
        for color_scheme in ("light", "dark"):
            late_payer_page = await run.open_phone_page(color_scheme=color_scheme)
            await late_payer_page.goto(link_url)
            await expect(late_payer_page.get_by_test_id("payment_link_status")).to_have_text("Sold out", timeout=30_000)
            self.checks.require(
                await late_payer_page.get_by_test_id("coin_option_USDC").count() == 0,
                message="a sold-out link shows coins",
            )
            await run.take_screenshot(late_payer_page, moment=f"payer_link_sold_out_{color_scheme}")
            await late_payer_page.context.close()
        sold_out_reply = await self.stack.http_client.post(
            f"{self.api.url}/public/payment-links/{payment_link_id}/invoices", json={"asset_symbol": "USDC"}
        )
        self.checks.require(
            sold_out_reply.status_code == 400 and sold_out_reply.json()["detail"] == "sold_out",
            message=f"a fourth slot answered {sold_out_reply.status_code} {sold_out_reply.text}",
        )
        payment_link = await self.read_payment_link(payment_link_id)
        self.checks.require(
            payment_link["status"] == "sold_out" and payment_link["paid_count"] == 2,
            message=f"sold link {payment_link}",
        )
        link_invoices = await self.api.read_list_pages(
            f"/payment-links/{payment_link_id}/invoices", headers=self.api.account_headers, limit=1, page_count=3
        )
        self.checks.require(
            {link_invoice["id"] for link_invoice in link_invoices} == paid_invoice_ids,
            message=f"link invoices {link_invoices}",
        )

        # The account's Links tab, at phone width.
        for color_scheme in ("light", "dark"):
            activity_page = await run.open_phone_page(color_scheme=color_scheme, signed_in=True)
            await activity_page.goto(f"{self.public_base_url}/activity")
            await activity_page.click("#payment_links_tab")
            link_row_sales = activity_page.get_by_test_id("payment_link_row_sales").first
            await expect(link_row_sales).to_contain_text("Sold 2 of 2", timeout=30_000)
            await run.take_screenshot(activity_page, moment=f"account_links_tab_{color_scheme}")
            await activity_page.get_by_test_id("payment_link_row").first.click()
            await expect(activity_page.locator("#payment_link_invoice_list > *")).to_have_count(2, timeout=30_000)
            await self.pages.check_open_sheets_fit_the_screen(activity_page, what="the link Drawer on /activity")
            await run.take_screenshot(activity_page, moment=f"account_link_drawer_{color_scheme}")
            await activity_page.context.close()

    async def check_race_for_the_last_slot(self, run: BrowserScenarioRun, *, destination: str) -> tuple[str, list[int]]:
        """A quantity-1 link raced for, then closed by the account; its id and the sorted statuses of the two
        requests."""
        # The race: two payers ask for the only slot of a quantity-1 link at the same moment.
        race_link_reply = await self.stack.http_client.post(
            f"{self.api.url}/payment-links",
            headers=self.api.account_headers,
            json={
                "price": {"amount": "1", "currency": "USD"},
                "accepted_assets": {self.network.chain_key: ["USDC"]},
                "quantity": 1,
                "destination_address": destination,
                "note": "Browser e2e: the last one",
            },
        )
        race_link_reply.raise_for_status()
        race_link_id = str(race_link_reply.json()["id"])
        race_replies = await self.request_last_slot_twice_at_once(race_link_id)
        race_statuses = sorted(reply.status_code for reply in race_replies)
        self.stack.log.write(
            "quantity_link_race", statuses=race_statuses, codes=[reply.json().get("detail") for reply in race_replies]
        )
        self.checks.require(
            race_statuses == [201, 400], message=f"two requests for the last slot answered {race_statuses}"
        )
        self.checks.require(
            next(reply for reply in race_replies if reply.status_code == 400).json()["detail"] == "sold_out",
            message="the losing slot request was not refused as sold_out",
        )
        race_invoice_count = await self.database.run_sql(
            f"SELECT count(*) FROM invoices WHERE payment_link_id = '{race_link_id}'"  # noqa: S608
        )
        self.checks.require(
            race_invoice_count == "1", message=f"the race link has {race_invoice_count} invoices, wanted 1"
        )
        race_link_url = f"{self.public_base_url}/l/{race_link_id}"
        race_payer_page = await run.open_phone_page()
        await race_payer_page.goto(race_link_url)
        await expect(race_payer_page.get_by_test_id("payment_link_status")).to_have_text(
            "All taken for now", timeout=30_000
        )
        await run.take_screenshot(race_payer_page, moment="payer_link_all_taken")

        # The account closes it from /activity (after the confirm); the payer page then says so.
        closing_page = await run.open_phone_page(signed_in=True)
        await closing_page.goto(f"{self.public_base_url}/activity")
        await closing_page.click("#payment_links_tab")
        await closing_page.get_by_test_id("payment_link_row").filter(has_text="the last one").click()
        await closing_page.click("#close_payment_link_button")
        await run.take_screenshot(closing_page, moment="account_link_close_confirm")
        await closing_page.click("#confirm_close_payment_link_button")
        await expect(closing_page.get_by_test_id("payment_link_row").filter(has_text="the last one")).to_contain_text(
            "Closed", timeout=30_000
        )
        await closing_page.context.close()
        await race_payer_page.reload()
        await expect(race_payer_page.get_by_test_id("payment_link_status")).to_have_text("Link closed", timeout=30_000)
        await race_payer_page.context.close()
        closed_reply = await self.stack.http_client.post(
            f"{self.api.url}/public/payment-links/{race_link_id}/invoices", json={"asset_symbol": "USDC"}
        )
        self.checks.require(
            closed_reply.status_code == 400 and closed_reply.json()["detail"] == "payment_link_closed",
            message=f"a closed link answered {closed_reply.status_code} {closed_reply.text}",
        )
        return race_link_id, race_statuses

    async def read_payment_link(self, payment_link_id: str) -> dict[str, object]:
        reply = await self.stack.http_client.get(
            f"{self.api.url}/payment-links/{payment_link_id}", headers=self.api.account_headers
        )
        reply.raise_for_status()
        return reply.json()

    async def request_last_slot_twice_at_once(self, payment_link_id: str) -> list[httpx.Response]:
        """Two payers' slot requests released together by a barrier, each on its own connection."""
        slot_url = f"{self.api.url}/public/payment-links/{payment_link_id}/invoices"
        return await self.api.post_at_once([(slot_url, {"asset_symbol": "USDC"}), (slot_url, {"asset_symbol": "USDC"})])
