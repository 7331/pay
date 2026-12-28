"""What a payer does on an invoice's page or a quantity link's, for the browser flow's scenarios."""

import re

from browser_scenario_run import PAYER_PHONE_VIEWPORT, BrowserScenarioRun
from injected_browser_wallet import InjectedBrowserWallet
from playwright.async_api import Page, expect


class PayerPageSteps:
    """The steps the scenarios share, on a payer page of one scenario's run."""

    def __init__(self, run: BrowserScenarioRun) -> None:
        self.run = run
        self.pages = run.pages
        self.checks = run.checks

    async def open_page(self, wallet: InjectedBrowserWallet) -> Page:
        """A phone page with the wallet in its browser."""
        payer_context = await self.run.open_payer_context(wallet)
        return self.run.watch_page(await payer_context.new_page())

    async def confirm_coin_and_network(self, payer_page: Page, *, asset_symbol: str) -> None:
        """The one tap before the address shows on an invoice whose coin is already fixed (one coin only): the coin row
        shows picked, no address or QR until the payer taps "Pay 5.00 USDC on Polygon"; then the send screen. A coin
        picked on the page commits and confirms with the same tap, so it needs no second one."""
        confirm_button = payer_page.locator("#pay_with_coin_button")
        await self.pages.expect_pay_with_coin_button_text(payer_page, asset_symbol=asset_symbol)
        self.checks.require(
            await payer_page.locator("#coin_choice_back_button").count() == 0, message="a fixed coin offers Back"
        )
        self.checks.require(
            await payer_page.get_by_test_id("invoice_deposit_address").count() == 0
            and await payer_page.get_by_test_id("invoice_qr").count() == 0,
            message="the address or QR shows before the coin and network are confirmed",
        )
        await confirm_button.click()
        await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)

    async def check_no_maker_marks(self, payer_page: Page) -> None:
        self.checks.require(
            await payer_page.get_by_test_id("creator_share_overlay").count() == 0,
            message="a payer sees the share overlay",
        )
        self.checks.require(
            await payer_page.locator("#payer_preview_bar").count() == 0, message="a payer sees the maker's preview bar"
        )
        self.checks.require(
            await payer_page.locator("#reopen_share_overlay_button").count() == 0,
            message="a payer sees the maker's share icon",
        )

    async def take_slot_on_link_page(self, payer_page: Page, *, link_url: str, asset_symbol: str) -> str:
        """The payer's way through /l/: pick the coin, "Pay 2.00 X on Polygon" (the one tap that takes the slot and
        confirms the coin and network), land on the invoice's send screen. Returns its id."""
        await payer_page.goto(link_url)
        await expect(payer_page.get_by_test_id("payment_link_status")).to_have_text("Choose how to pay", timeout=30_000)
        await payer_page.get_by_test_id(f"coin_option_{asset_symbol}").click()
        await self.pages.expect_pay_with_coin_button_text(payer_page, asset_symbol=asset_symbol)
        await payer_page.click("#pay_with_coin_button")
        await payer_page.wait_for_url(re.compile(r"/i/inv_"))
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)
        return self.pages.read_invoice_id(payer_page.url)

    async def take_layout_shots(self, payer_page: Page, *, moment: str) -> None:
        """The screen at 360 and 430 px besides the default 390: no sideways scroll."""
        for width, height in ((360, 740), (430, 932)):
            await payer_page.set_viewport_size({"width": width, "height": height})
            await payer_page.wait_for_timeout(300)
            self.checks.require(
                not await self.pages.scrolls_sideways(payer_page), message=f"{moment} scrolls sideways at {width} px"
            )
            await self.run.take_screenshot(payer_page, moment=f"{moment}_{width}px")
        await payer_page.set_viewport_size(PAYER_PHONE_VIEWPORT)

    async def check_transaction_hash_in_sheet(
        self, payer_page: Page, *, transaction_hash_text: str, expected: re.Pattern[str]
    ) -> str:
        """Type a hash into the open "I've paid" sheet, check it, and match the one sentence it answers."""
        await self.pages.check_open_sheets_fit_the_screen(payer_page, what='the "I\'ve paid" sheet')
        await payer_page.locator("#transaction_hash_input").fill(transaction_hash_text)
        await payer_page.click("#check_transaction_hash_button")
        check_message = payer_page.get_by_test_id("payment_check_message")
        await expect(check_message).to_have_text(expected, timeout=60_000)
        return await check_message.inner_text()

    async def hide_and_show_page(self, payer_page: Page) -> None:
        """What a trip to the wallet app does to the page: `visibilitychange` to hidden, then back to visible. Headless
        Chromium never hides a page by itself, so `document.visibilityState` is overridden around each event."""
        await payer_page.evaluate("""() => {
          for (const visibilityState of ["hidden", "visible"]) {
            Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibilityState })
            document.dispatchEvent(new Event("visibilitychange"))
          }
          delete document.visibilityState
        }""")

    async def pay_with_wallet_and_wait_for_lock(self, payer_page: Page, *, wallet: InjectedBrowserWallet) -> str:
        """Tap "Pay with wallet" and wait for the hash and the lock; the one transaction's hash."""
        await payer_page.click("#pay_with_wallet_button")
        await expect(payer_page.get_by_test_id("invoice_wallet_message")).to_contain_text(
            "Sent. This page updates by itself", timeout=30_000
        )
        await expect(payer_page.locator("#pay_with_wallet_button")).to_have_text("Waiting for confirmation…")
        self.checks.require(
            len(wallet.sent_transaction_hashes) == 1, message=f"wallet sent {wallet.sent_transaction_hashes}"
        )
        return wallet.sent_transaction_hashes[0]
