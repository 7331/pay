"""Browser scenario 10 (e2e/browser_flow.py): /settings on a narrow phone, and the per-network defaults saved there."""

import re

from account_passkey_session import ACCOUNT_SESSION_COOKIE_NAME
from browser_scenario_run import BROWSER_LOCALE, BrowserScenarioRun
from flow_command import Scenarios
from fork_stack import ForkStack
from gateway_pages import GatewayPages
from json_documents import JsonDocuments
from playwright.async_api import Browser, Page, ViewportSize, expect
from scenario_invoices import ScenarioInvoices

PUBLIC_BASE_HOST = "localhost"
# A 375 px iPhone (SE 3rd gen, 12 mini): the narrowest phone the pages are built for. In Chromium: Playwright's WebKit
# does not send a Secure cookie to http://localhost, so it cannot be signed in on the stack.
NARROW_PHONE_VIEWPORT: ViewportSize = {"width": 375, "height": 667}
SETTINGS_GROUP_HEADINGS = ["Getting paid", "Payer page", "Security", "Connect", "Records"]
SETTINGS_SHEET_ROW_IDS = [
    "settings_payout_address_row",
    "settings_accepted_coins_row",
    "settings_support_contact_row",
    "settings_passkeys_row",
    "settings_discord_row",
    "settings_webhook_row",
    "settings_api_tokens_row",
    "settings_invoice_export_row",
]
CHAIN_LIFETIME_MINUTES = 45
CHAIN_ACCURACY_PERCENT = "2.5"


class SettingsPageScenarios:
    """The account's own time to pay and shortfall for a network, saved on /settings and taken by what it makes."""

    def __init__(self, stack: ForkStack, *, browser: Browser) -> None:
        self.stack = stack
        self.browser = browser
        self.checks = stack.checks
        self.network = stack.chain.network
        self.api = stack.api
        self.public_base_url = stack.addresses.public_base_url
        self.pages = GatewayPages()
        self.documents = JsonDocuments()
        self.invoices = ScenarioInvoices(stack)

    def scenarios(self) -> Scenarios:
        return {
            "scenario_settings_per_chain_defaults_and_sheet_widths": (
                self.scenario_settings_per_chain_defaults_and_sheet_widths
            )
        }

    async def scenario_settings_per_chain_defaults_and_sheet_widths(self) -> dict[str, object]:
        """/settings at 375 px: the groups in order, every row's sheet within the screen; the Coins sheet's per-network
        time to pay and shortfall saved and taken by an invoice made on / with Options left empty, an account invoice
        and a quantity link's payer invoice made without them over the API, but not by an invoice that names its own; an
        unknown network and an out-of-bounds shortfall refused; everything cleared again at the end."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="settings_widths")
        page = await self.open_narrow_phone_page(run)
        try:
            await self.check_settings_sheets_fit(page, run=run)
            await self.save_chain_defaults_in_coins_sheet(page, run=run)
            form_invoice = await self.api.read_invoice(await self.create_invoice_on_front_page(page))
            self.check_invoice_takes_chain_defaults(form_invoice, what="/'s invoice with Options left empty")
            defaulted_invoice = await self.invoices.create_within_write_budget(
                amount="2", currency="USD", asset_symbols=["USDC"]
            )
            self.check_invoice_takes_chain_defaults(defaulted_invoice, what="an API invoice without terms")
            explicit_invoice = await self.invoices.create_within_write_budget(
                amount="2",
                currency="USD",
                asset_symbols=["USDC"],
                lifetime_seconds=600,
                underpayment_tolerance_percent="0.5",
            )
            self.checks.require(
                explicit_invoice["underpayment_tolerance_percent"] == "0.5"
                and abs(self.invoices.measure_lifetime_seconds(explicit_invoice) - 600) < 5,
                message=f"an API invoice with its own terms: {explicit_invoice}",
            )
            link_invoice_id = await self.check_link_payer_invoice_takes_chain_defaults()
            await self.check_chain_default_refusals()
            run.check_no_page_errors()
            return {"form_invoice_id": form_invoice["id"], "defaulted_invoice_id": defaulted_invoice["id"],
                    "explicit_invoice_id": explicit_invoice["id"], "link_invoice_id": link_invoice_id,
                    "screenshots": run.screenshot_paths}  # fmt: skip
        finally:
            # Every later scenario expects the server's 30 minutes and 1%.
            cleared = await self.save_account_settings(
                chain_settings={
                    self.network.chain_key: {"invoice_lifetime_seconds": None, "underpayment_tolerance_percent": None}
                },
            )
            self.checks.require(
                self.read_saved_terms(cleared) == {self.network.chain_key: (None, None)},
                message=f"the defaults did not clear: {cleared}",
            )
            await page.context.close()

    async def open_narrow_phone_page(self, run: BrowserScenarioRun) -> Page:
        """A signed-in 375 px phone page: mobile viewport, touch, no motion."""
        phone_context = await run.browser.new_context(
            viewport=NARROW_PHONE_VIEWPORT,
            locale=BROWSER_LOCALE,
            device_scale_factor=2,
            is_mobile=True,
            has_touch=True,
            reduced_motion="reduce",
        )
        await phone_context.add_cookies(
            [
                {
                    "name": ACCOUNT_SESSION_COOKIE_NAME,
                    "value": run.stack.account_session_token,
                    "domain": PUBLIC_BASE_HOST,
                    "path": "/",
                    "secure": True,
                    "httpOnly": True,
                    "sameSite": "Strict",
                }
            ]
        )
        return run.watch_page(await phone_context.new_page())

    async def check_settings_sheets_fit(self, page: Page, *, run: BrowserScenarioRun) -> None:
        """/settings' groups in order, and every row's sheet within the 375 px screen."""
        await page.goto(f"{self.public_base_url}/settings")
        await expect(page.locator("#settings_accepted_coins_row")).to_be_visible(timeout=30_000)
        headings = [heading.strip() for heading in await page.locator("h2").all_inner_texts()]
        self.checks.require(headings == SETTINGS_GROUP_HEADINGS, message=f"/settings groups read {headings}")
        self.checks.require(not await self.pages.scrolls_sideways(page), message="/settings scrolls sideways at 375 px")
        await run.take_screenshot(page, moment="settings")
        for row_id in SETTINGS_SHEET_ROW_IDS:
            await page.click(f"#{row_id}")
            await expect(page.get_by_role("dialog").first).to_be_visible()
            if row_id == "settings_invoice_export_row":
                await page.fill("#settings_invoice_export_from_input", "2026-10-01")
                await page.fill("#settings_invoice_export_to_input", "2026-10-22")
            await self.pages.check_open_sheets_fit_the_screen(page, what=f"{row_id}'s sheet")
            await run.take_screenshot(page, moment=f"{row_id}_sheet")
            await page.keyboard.press("Escape")
            await expect(page.get_by_role("dialog")).to_have_count(0)

    async def save_chain_defaults_in_coins_sheet(self, page: Page, *, run: BrowserScenarioRun) -> None:
        """The Coins sheet's section for the fork's network: a wrong window refused under its field, then this network's
        time to pay and shortfall saved, and shown again after a reload."""
        await page.click("#settings_accepted_coins_row")
        await expect(page.locator(f"#settings_chain_section_{self.network.chain_key}")).to_be_visible()
        await expect(page.locator(f"#settings_finality_note_{self.network.chain_key}")).to_contain_text("finalized")
        self.checks.require(
            await page.locator(f"#settings_confirmations_input_{self.network.chain_key}").count() == 0,
            message="an EVM network offers a confirmation count",
        )
        lifetime_input = page.locator(f"#settings_lifetime_minutes_input_{self.network.chain_key}")
        await lifetime_input.fill("3")
        await expect(page.locator(f"#settings_lifetime_minutes_error_{self.network.chain_key}")).to_be_visible()
        await expect(page.locator("#settings_save_accepted_coins_button")).to_be_disabled()
        await lifetime_input.fill(str(CHAIN_LIFETIME_MINUTES))
        # Typed with a decimal comma, as a comma locale writes it: read as 2.5, never as an empty field's default.
        await page.locator(f"#settings_underpayment_tolerance_percent_input_{self.network.chain_key}").fill(
            CHAIN_ACCURACY_PERCENT.replace(".", ",")
        )
        await self.pages.check_open_sheets_fit_the_screen(page, what="the filled Coins sheet")
        await run.take_screenshot(page, moment="coins_sheet_filled")
        await page.click("#settings_save_accepted_coins_button")
        await expect(page.get_by_role("dialog")).to_have_count(0)
        session = await self.read_account_session()
        self.checks.require(
            self.read_saved_terms(session)
            == {self.network.chain_key: (CHAIN_LIFETIME_MINUTES * 60, CHAIN_ACCURACY_PERCENT)},
            message=f"the session after Save: {session}",
        )
        await page.reload()
        await page.click("#settings_accepted_coins_row")
        await expect(page.locator(f"#settings_lifetime_minutes_input_{self.network.chain_key}")).to_have_value(
            str(CHAIN_LIFETIME_MINUTES)
        )
        await page.keyboard.press("Escape")
        await expect(page.get_by_role("dialog")).to_have_count(0)

    async def create_invoice_on_front_page(self, page: Page) -> str:
        """/ at 375 px with Options left empty ("Network default"), its sheets within the screen; returns the invoice
        id."""
        await page.goto(f"{self.public_base_url}/")
        await expect(page.locator("#create_button")).to_be_enabled(timeout=30_000)
        await page.click("#invoice_options_button")
        await expect(page.locator("#lifetime_minutes_input")).to_have_attribute("placeholder", "Network default")
        await self.pages.check_open_sheets_fit_the_screen(page, what="the options sheet on /")
        await page.click("#invoice_options_done_button")
        await expect(page.get_by_role("dialog")).to_have_count(0)
        await page.click("#accepted_coins_button")
        await expect(page.locator('[data-testid^="accepted_coin_toggle_"]').first).to_be_visible()
        await self.pages.check_open_sheets_fit_the_screen(page, what="the coins sheet on /")
        await page.keyboard.press("Escape")
        await expect(page.get_by_role("dialog")).to_have_count(0)
        await page.fill("#amount_input", "2")
        await page.click("#create_button")
        await page.wait_for_url(re.compile(r"/i/inv_"), timeout=30_000)
        await expect(page.get_by_test_id("creator_share_overlay")).to_be_visible()
        await self.pages.check_open_sheets_fit_the_screen(page, what="the share Drawer")
        return self.pages.read_invoice_id(page.url)

    async def check_link_payer_invoice_takes_chain_defaults(self) -> str:
        """A quantity link made without terms reads null and gives its payer's invoice the network's; returns its id."""
        link_reply = await self.stack.http_client.post(
            f"{self.api.url}/payment-links",
            headers=self.api.account_headers,
            json={
                "price": {"amount": "2", "currency": "USD"},
                "accepted_assets": {self.network.chain_key: ["USDC"]},
                "quantity": 1,
                "note": "Browser e2e: chain default link",
            },
        )
        self.checks.require(link_reply.status_code == 201, message=f"link: {link_reply.status_code} {link_reply.text}")
        payment_link = link_reply.json()
        self.checks.require(
            payment_link["lifetime_seconds"] is None and payment_link["underpayment_tolerance_percent"] is None,
            message=f"a link made without terms reads {payment_link['lifetime_seconds']}, "
            f"{payment_link['underpayment_tolerance_percent']}",
        )
        slot_reply = await self.stack.http_client.post(
            f"{self.api.url}/public/payment-links/{payment_link['id']}/invoices",
            json={"asset_symbol": "USDC", "chain_id": self.network.chain_key},
        )
        self.checks.require(slot_reply.status_code == 201, message=f"slot: {slot_reply.status_code} {slot_reply.text}")
        link_invoice = await self.api.read_invoice(str(slot_reply.json()["id"]))
        self.check_invoice_takes_chain_defaults(link_invoice, what="the link payer's invoice")
        close_reply = await self.stack.http_client.post(
            f"{self.api.url}/payment-links/{payment_link['id']}/close", headers=self.api.account_headers
        )
        close_reply.raise_for_status()
        return str(link_invoice["id"])

    async def check_chain_default_refusals(self) -> None:
        """An unknown network and a shortfall out of bounds are refused."""
        unknown_reply = await self.stack.http_client.patch(
            f"{self.api.url}/account",
            json={"chain_settings": {"no_such_chain": {"invoice_lifetime_seconds": 600}}},
            headers=self.api.account_headers,
        )
        self.checks.require(
            unknown_reply.status_code == 400 and unknown_reply.json()["code"] == "chain_not_enabled",
            message=f"an unknown network answered {unknown_reply.status_code} {unknown_reply.text}",
        )
        bounds_reply = await self.stack.http_client.patch(
            f"{self.api.url}/account",
            json={"chain_settings": {self.network.chain_key: {"underpayment_tolerance_percent": "5.01"}}},
            headers=self.api.account_headers,
        )
        self.checks.require(
            bounds_reply.status_code in {400, 422},
            message=f"5.01% answered {bounds_reply.status_code} {bounds_reply.text}",
        )

    def check_invoice_takes_chain_defaults(self, invoice: dict[str, object], *, what: str) -> None:
        window_seconds = self.invoices.measure_lifetime_seconds(invoice)
        self.checks.require(
            invoice["underpayment_tolerance_percent"] == CHAIN_ACCURACY_PERCENT
            and abs(window_seconds - CHAIN_LIFETIME_MINUTES * 60) < 5,
            message=f"{what}: {invoice['underpayment_tolerance_percent']}% and {window_seconds} s, wanted the network's "
            f"{CHAIN_ACCURACY_PERCENT}% and {CHAIN_LIFETIME_MINUTES} min",
        )

    async def read_account_session(self) -> dict[str, object]:
        reply = await self.stack.http_client.get(f"{self.api.url}/sessions/current", headers=self.api.account_headers)
        reply.raise_for_status()
        return reply.json()

    async def save_account_settings(self, **fields: object) -> dict[str, object]:
        reply = await self.stack.http_client.patch(
            f"{self.api.url}/account", json=fields, headers=self.api.account_headers
        )
        self.checks.require(
            reply.status_code == 200, message=f"PATCH /account {fields} answered {reply.status_code} {reply.text}"
        )
        return reply.json()

    def read_saved_terms(self, session: dict[str, object]) -> dict[str, tuple[object, object]]:
        """Every enabled network's saved (invoice lifetime in seconds, shortfall in percent); None where nothing is."""
        saved_settings = self.documents.read_object(session, "chain_settings")
        return {
            chain_key: (
                self.documents.read_value(saved_settings, chain_key, "invoice_lifetime_seconds"),
                self.documents.read_value(saved_settings, chain_key, "underpayment_tolerance_percent"),
            )
            for chain_key in saved_settings
        }
