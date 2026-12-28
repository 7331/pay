"""The form on `/` that makes an invoice or a quantity link, as the account and as a visitor fill it."""

import re

from browser_scenario_run import BROWSER_LOCALE, PAYER_PHONE_VIEWPORT, BrowserScenarioRun
from playwright.async_api import Page, expect
from pydantic import BaseModel


class AccountFormEntry(BaseModel):
    currency: str
    assets: list[str]
    destination_address: str
    note: str
    amount: str
    lifetime_minutes: int | None = None
    # Above 1, / makes a quantity link (/l/...) instead of an invoice.
    quantity: int | None = None


class FrontPageForm:
    """Fills `/` in one scenario's browser and follows the maker to the page of the link it made."""

    def __init__(self, run: BrowserScenarioRun) -> None:
        self.run = run
        self.pages = run.pages
        self.checks = run.checks
        self.api = run.stack.api
        self.native_symbol = run.stack.chain.network.native_symbol
        self.public_base_url = run.stack.addresses.public_base_url

    async def create_link_as_account(self, entry: AccountFormEntry) -> str:
        """Fill / the way an account does, submit, land on the invoice under the share overlay, check its link and QR,
        close it; the account's own invoice opened afresh still says it is the payer's view. Returns the link."""
        account_page = await self.run.open_account_page()
        await self.fill_as_account(account_page, entry=entry)
        await account_page.click("#create_button")
        link_url = await self.run.read_link_from_share_overlay(account_page, who="account")
        await self.pages.close_share_overlay_and_check_payer_preview(account_page)
        # The account's tab bar belongs to its own pages, never to a payer page, even signed in.
        self.checks.require(
            await account_page.locator("#account_tab_new").count() == 0,
            message="the account tab bar shows on the payer page",
        )
        # Without this tab's history entry, the signed-in owner is still told it is the payer's view, with no share
        # icon.
        owner_page = self.run.watch_page(await account_page.context.new_page())
        await owner_page.goto(link_url)
        await expect(owner_page.locator("#payer_preview_bar")).to_be_visible(timeout=30_000)
        self.checks.require(
            await owner_page.locator("#reopen_share_overlay_button").count() == 0,
            message="a fresh tab got the creating tab's share icon",
        )
        await account_page.context.close()
        return link_url

    async def fill_as_account(self, account_page: Page, *, entry: AccountFormEntry) -> None:
        """/ filled as the entry says, signed in, up to the create button: the options in their sheet, the coins in
        theirs, the receiver behind "Change" and the note behind "Add a note"."""
        await account_page.goto(f"{self.public_base_url}/")
        await expect(account_page.locator("#account_sheet_trigger")).to_have_text(re.compile(r"^@"))
        await expect(account_page.locator("#create_button")).to_be_enabled()
        await expect(account_page.locator("#account_tab_new")).to_have_attribute("aria-current", "page")
        # A refused submit marks the field under itself, and typing clears it.
        await account_page.fill("#amount_input", "")
        await account_page.click("#create_button")
        await expect(account_page.locator("#amount_error")).to_contain_text("amount")
        self.checks.require(
            await account_page.locator("#form_message_area").count() == 0, message="/ put a field's error by the button"
        )
        await self.run.take_screenshot(account_page, moment="account_form_field_error")
        await account_page.click("#invoice_options_button")
        await expect(account_page.locator("#quantity_input")).to_be_visible()
        await self.pages.check_open_sheets_fit_the_screen(account_page, what="the options sheet")
        # The stack enables only local_fork, so the options show no chain picker.
        self.checks.require(
            await account_page.locator("#chain_select").count() == 0,
            message="the options show a chain picker with one chain enabled",
        )
        await account_page.click("#currency_select")
        await account_page.get_by_role("option", name=entry.currency, exact=True).click()
        if entry.quantity is not None:
            await account_page.fill("#quantity_input", str(entry.quantity))
        if entry.lifetime_minutes is not None:
            await account_page.fill("#lifetime_minutes_input", str(entry.lifetime_minutes))
        await self.run.take_screenshot(account_page, moment="account_form_options")
        await account_page.click("#invoice_options_done_button")
        await expect(account_page.locator("#invoice_options_sheet")).to_have_count(0)
        await account_page.fill("#amount_input", entry.amount)
        await expect(account_page.locator("#amount_error")).to_have_count(0)
        await account_page.click("#accepted_coins_button")
        coin_toggles = account_page.locator('[data-testid^="accepted_coin_toggle_"]')
        await expect(coin_toggles.first).to_be_visible()
        await self.pages.check_open_sheets_fit_the_screen(account_page, what="the coins sheet on /")
        # Tick the wanted coins first, then untick the rest: the picker keeps at least one ticked.
        for wanted in (True, False):
            for coin_toggle in await coin_toggles.all():
                symbol = str(await coin_toggle.get_attribute("data-testid")).removeprefix("accepted_coin_toggle_")
                is_pressed = await coin_toggle.get_attribute("aria-pressed") == "true"
                if await coin_toggle.is_enabled() and (symbol in entry.assets) == wanted and is_pressed != wanted:
                    await coin_toggle.click()
        ticked_assets = [
            str(await coin_toggle.get_attribute("data-testid")).removeprefix("accepted_coin_toggle_")
            for coin_toggle in await coin_toggles.all()
            if await coin_toggle.get_attribute("aria-pressed") == "true"
        ]
        self.checks.require(
            sorted(ticked_assets) == sorted(entry.assets),
            message=f"account form coins {ticked_assets}, wanted {entry.assets}",
        )
        await account_page.click("#accepted_coins_done_button")
        await expect(account_page.locator("#accepted_coins_summary")).to_have_text(", ".join(ticked_assets))
        # Signed in the receiver starts as the payout address, shown short; "Change" gives the whole field.
        await account_page.click("#change_receiver_address_button")
        await account_page.fill("#receiver_address_input", entry.destination_address)
        await account_page.click("#add_note_button")
        await account_page.fill("#note_input", entry.note)
        # The note opens with a Motion spring, which `animations="disabled"` doesn't skip.
        await account_page.wait_for_timeout(500)
        await self.run.take_screenshot(account_page, moment="account_form_filled")

    async def create_link_signed_out(self, *, receiver_address: str, note: str) -> str:
        """A visitor with no account on `/` (no account tab bar): an amount below $1 and a missing receiver are refused
        under their own fields, then the receiver, a note behind "Add a note", the $1 chip and "Create link" make a
        one-off invoice and land on its page under the share Drawer. A tap on a coin through the Drawer selects nothing;
        after "Done" the commit stays disabled for the maker; a reload keeps the share icon, not the Drawer; Back gives
        a fresh form. Returns the invoice page's URL."""
        visitor_context = await self.run.browser.new_context(
            viewport=PAYER_PHONE_VIEWPORT,
            locale=BROWSER_LOCALE,
            device_scale_factor=3,
            is_mobile=True,
            has_touch=True,
        )
        visitor_page = self.run.watch_page(await visitor_context.new_page())
        await visitor_page.goto(f"{self.public_base_url}/")
        await expect(visitor_page.locator("#account_sheet_trigger")).to_have_text("Sign in")
        await expect(visitor_page.locator("#create_button")).to_be_enabled()
        self.checks.require(
            await visitor_page.locator("#account_tab_new").count() == 0,
            message="a signed-out visitor sees the account tab bar",
        )
        # The default coins are ticked: POL, USDC and USDT, whatever else the chain lists.
        await expect(visitor_page.locator("#accepted_coins_summary")).to_have_text(f"{self.native_symbol}, USDC, USDT")
        await visitor_page.get_by_test_id("quick_amount_1").click()
        await visitor_page.click("#create_button")
        await expect(visitor_page.locator("#receiver_address_error")).to_contain_text("wallet address")
        self.checks.require(
            await visitor_page.locator("#add_note_button").count() == 0,
            message="the note is offered before the address is valid",
        )
        await visitor_page.fill("#receiver_address_input", receiver_address)
        await visitor_page.click("#add_note_button")
        await visitor_page.fill("#note_input", note)
        # The note opens with a Motion spring, which `animations="disabled"` doesn't skip.
        await visitor_page.wait_for_timeout(500)
        await visitor_page.fill("#amount_input", "0.50")
        await visitor_page.click("#create_button")
        await expect(visitor_page.locator("#amount_error")).to_contain_text("$1")
        await self.run.take_screenshot(visitor_page, moment="visitor_form_refusals")
        await visitor_page.get_by_test_id("quick_amount_1").click()
        await visitor_page.click("#create_button")
        link_url = await self.run.read_link_from_share_overlay(visitor_page, who="visitor")
        # The overlay says where the money goes and in what, so a wrong paste is caught before sharing.
        await expect(visitor_page.locator("#share_receiver_line")).to_contain_text(receiver_address[-4:])
        await expect(visitor_page.locator("#share_receiver_line")).to_contain_text(f"{self.native_symbol}, USDC, USDT")
        # A tap where a coin sits, through the open Drawer, must not reach it: the coin choice is one-way on the server.
        usdc_option = visitor_page.get_by_test_id("coin_option_USDC")
        await expect(usdc_option).to_have_count(1, timeout=30_000)
        usdc_option_box = await usdc_option.bounding_box()
        if usdc_option_box is None:
            raise AssertionError("no box for the USDC coin row")
        await visitor_page.mouse.click(
            usdc_option_box["x"] + usdc_option_box["width"] / 2, usdc_option_box["y"] + usdc_option_box["height"] / 2
        )
        await visitor_page.wait_for_timeout(600)
        self.checks.require(
            await usdc_option.get_attribute("aria-checked") == "false",
            message="a tap through the share Drawer selected a coin",
        )
        if await visitor_page.get_by_test_id("creator_share_overlay").count() == 0:
            await visitor_page.click("#reopen_share_overlay_button")
            await expect(visitor_page.get_by_test_id("creator_share_overlay")).to_be_visible()
        await self.pages.close_share_overlay_and_check_payer_preview(visitor_page)
        await self.run.take_screenshot(visitor_page, moment="visitor_payer_preview")
        await usdc_option.click()
        await expect(visitor_page.locator("#pay_with_coin_button")).to_be_disabled()
        await visitor_page.click("#coin_choice_back_button")
        await visitor_page.reload()
        await expect(visitor_page.locator("#reopen_share_overlay_button")).to_be_visible(timeout=30_000)
        self.checks.require(
            await visitor_page.get_by_test_id("creator_share_overlay").count() == 0,
            message="a reload reopened the share Drawer",
        )
        await visitor_page.go_back()
        await visitor_page.wait_for_url(f"{self.public_base_url}/")
        await expect(visitor_page.locator("#amount_input")).to_have_value("5")
        await expect(visitor_page.locator("#accepted_coins_summary")).to_have_text(f"{self.native_symbol}, USDC, USDT")
        self.checks.require(
            await visitor_page.locator("#receiver_address_input").input_value() == "", message="Back kept the receiver"
        )
        # "Make another" goes back to a form that keeps the receiver.
        await visitor_page.go_forward()
        await visitor_page.click("#reopen_share_overlay_button")
        await visitor_page.click("#make_another_invoice_button")
        await visitor_page.wait_for_url(f"{self.public_base_url}/")
        await expect(visitor_page.locator("#receiver_address_input")).to_have_value(receiver_address)
        await self.run.take_screenshot(visitor_page, moment="visitor_make_another_keeps_receiver")
        await visitor_context.close()
        unpicked_invoice = await self.api.read_public_invoice(self.pages.read_invoice_id(link_url))
        self.checks.require(unpicked_invoice["status"] == "awaiting_asset", message="the maker's taps committed a coin")
        self.checks.require(
            unpicked_invoice["chain"] is None and unpicked_invoice["asset"] is None,
            message=f"before the pick: network {unpicked_invoice['chain']}, coin {unpicked_invoice['asset']}",
        )
        return link_url
