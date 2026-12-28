"""One browser scenario's pages."""

from pathlib import Path
import re

from fork_stack import ForkStack
from gateway_pages import GatewayPages
from injected_browser_wallet import InjectedBrowserWallet
from playwright.async_api import Browser, BrowserContext, Page, ViewportSize, expect

PAYER_PHONE_VIEWPORT: ViewportSize = {"width": 390, "height": 844}
ACCOUNT_DESKTOP_VIEWPORT: ViewportSize = {"width": 1280, "height": 900}
# The payer pages speak the browser's language (PLAN.md section 10); the e2e reads their English, so every context
# pins it rather than inheriting the machine's locale.
BROWSER_LOCALE = "en-US"


class BrowserScenarioRun:
    """One scenario's browser state: the pages it opens, numbered screenshots and the page errors seen."""

    def __init__(self, stack: ForkStack, *, browser: Browser, scenario_name: str) -> None:
        self.stack = stack
        self.browser = browser
        self.scenario_name = scenario_name
        self.pages = GatewayPages()
        self.checks = stack.checks
        self.screenshot_folder = stack.scratch_folder / "screenshots"
        self.screenshot_paths: list[str] = []
        self.page_errors: list[str] = []

    async def open_account_page(self) -> Page:
        """A desktop page signed in as the account: the session the stack's passkey sign-up opened."""
        account_context = await self.browser.new_context(viewport=ACCOUNT_DESKTOP_VIEWPORT, locale=BROWSER_LOCALE)
        await self.sign_in(account_context)
        return self.watch_page(await account_context.new_page())

    async def open_phone_page(self, *, color_scheme: str = "light", signed_in: bool = False) -> Page:
        """A 390 px phone page, light or dark, signed out or as the account; no motion in the screenshots' way."""
        phone_context = await self.browser.new_context(
            viewport=PAYER_PHONE_VIEWPORT,
            locale=BROWSER_LOCALE,
            device_scale_factor=3,
            is_mobile=True,
            has_touch=True,
            reduced_motion="reduce",
            color_scheme="dark" if color_scheme == "dark" else "light",
        )
        if signed_in:
            await self.sign_in(phone_context)
        return self.watch_page(await phone_context.new_page())

    async def open_payer_context(self, wallet: InjectedBrowserWallet) -> BrowserContext:
        """A phone's browser with the wallet installed in it."""
        payer_context = await self.browser.new_context(
            viewport=PAYER_PHONE_VIEWPORT,
            locale=BROWSER_LOCALE,
            device_scale_factor=3,
            is_mobile=True,
            has_touch=True,
            # No entrance motion or QR scan line in the way of the screenshots and the QR decode.
            reduced_motion="reduce",
        )
        await wallet.install(payer_context)
        return payer_context

    async def sign_in(self, browser_context: BrowserContext) -> None:
        await self.stack.passkey_session.sign_in_browser_context(
            browser_context, session_token=self.stack.account_session_token
        )

    def watch_page(self, page: Page) -> Page:
        """Keep the errors the page throws or logs for ``check_no_page_errors``."""
        page.on("pageerror", lambda error: self.page_errors.append(f"{page.url}: {error}"))
        page.on(
            "console",
            lambda message: (
                self.page_errors.append(f"{page.url}: console {message.text}") if message.type == "error" else None
            ),
        )
        return page

    async def take_screenshot(self, page: Page, *, moment: str) -> Path:
        screenshot_name = f"{self.scenario_name}_{len(self.screenshot_paths) + 1:02d}_{moment}.png"
        # Finite CSS animations (a dialog zooming in) jump to their end, so the shot shows what settled. Playwright makes
        # the folder.
        await page.screenshot(path=self.screenshot_folder / screenshot_name, full_page=True, animations="disabled")
        self.screenshot_paths.append(screenshot_name)
        return self.screenshot_folder / screenshot_name

    async def read_link_from_share_overlay(
        self, maker_page: Page, *, who: str, link_path_pattern: str = r"/i/inv_"
    ) -> str:
        """After "Create link": the maker is on /i/inv_... (a quantity link: /l/lnk_...) under the share overlay, whose
        link is the address bar and whose QR reads the link. Returns the link."""
        await maker_page.wait_for_url(re.compile(link_path_pattern))
        await expect(maker_page.get_by_test_id("creator_share_overlay")).to_be_visible()
        await self.pages.check_open_sheets_fit_the_screen(maker_page, what=f"the {who}'s share overlay")
        link_url = str(await maker_page.locator("#invoice_link_text").text_content()).strip()
        self.checks.require(
            link_url == maker_page.url,
            message=f"the overlay's link {link_url!r} is not the address bar {maker_page.url!r}",
        )
        await self.take_screenshot(maker_page, moment=f"{who}_share_overlay")
        decoded_link = await self.pages.decode_qr_code(
            maker_page.locator("#invoice_link_qr"),
            screenshot_path=self.screenshot_folder / f"{self.scenario_name}_{who}_qr.png",
        )
        self.stack.log.write(f"{who}_link_qr", link_url=link_url, decoded=decoded_link)
        self.checks.require(
            decoded_link == link_url, message=f"the {who}'s share QR reads {decoded_link!r}, the link is {link_url!r}"
        )
        return link_url

    def check_no_page_errors(self) -> None:
        self.checks.require(not self.page_errors, message=f"the pages reported errors: {self.page_errors}")
