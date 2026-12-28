"""The gateway's pages in a browser, for every flow that opens them: what they show, the wallet a payer has in them, the
form on `/`, and one scenario's contexts, screenshots and page errors."""

import asyncio
from datetime import datetime
from pathlib import Path
import re

from eth_account.messages import encode_defunct
from eth_account.signers.local import LocalAccount
from flow_checks import FlowChecks
from fork_chains import ForkChainClient
from fork_stack import ForkStack
from json_documents import JSONDocuments
from playwright.async_api import Browser, BrowserContext, Locator, Page, ViewportSize, expect
from pydantic import BaseModel

PAYER_PHONE_VIEWPORT: ViewportSize = {"width": 390, "height": 844}
ACCOUNT_DESKTOP_VIEWPORT: ViewportSize = {"width": 1280, "height": 900}
# The payer pages speak the browser's language; the e2e reads their English, so every context
# pins it rather than inheriting the machine's locale.
BROWSER_LOCALE = "en-US"
PAGE_STATUS_TIMEOUT_MILLISECONDS = 180_000
# Every element of every open dialog (a Drawer and a Dialog are both role="dialog") must lie within the viewport, and
# no scroll area in one may be wider than its view: a sheet's own scroller clips sideways overflow (as on iOS, where a
# date field once pushed the export sheet off the screen), so the document's width alone would not show it. Text cut
# with an ellipsis and form fields scrolling their own value are their own business. Finite animations are awaited
# first, so a Dialog zooming in is measured at its end.
OPEN_SHEET_OVERFLOW_SCRIPT = """async () => {
    await Promise.all(document.getAnimations()
        .filter((animation) => animation.effect?.getComputedTiming().iterations !== Infinity)
        .map((animation) => animation.finished.catch(() => null)));
    const viewportWidth = document.documentElement.clientWidth;
    const problems = [];
    if (document.documentElement.scrollWidth > viewportWidth) {
        problems.push(`document ${document.documentElement.scrollWidth} px wide in ${viewportWidth}`);
    }
    const describe = (element) => element.id ? `#${element.id}`
        : element.dataset.testid ? `[data-testid=${element.dataset.testid}]`
        : `${element.tagName.toLowerCase()}.${String(element.className).split(" ").slice(0, 3).join(".")}`;
    for (const sheet of document.querySelectorAll('[role="dialog"], [role="alertdialog"]')) {
        for (const element of [sheet, ...sheet.querySelectorAll("*")]) {
            const style = getComputedStyle(element);
            if (style.display === "none" || style.visibility === "hidden" || element.closest(".sr-only")) continue;
            const box = element.getBoundingClientRect();
            if (box.width === 0) continue;
            if (box.right > viewportWidth + 1 || box.left < -1) {
                problems.push(`${describe(element)} spans ${Math.round(box.left)} to ${Math.round(box.right)} px`);
            }
            const scrollsItsOwnText = style.textOverflow === "ellipsis" || ["INPUT", "TEXTAREA"].includes(element.tagName);
            if (!scrollsItsOwnText && style.overflowX !== "visible" && element.scrollWidth > element.clientWidth + 1) {
                problems.push(`${describe(element)} holds ${element.scrollWidth} px in ${element.clientWidth}`);
            }
        }
    }
    return problems.slice(0, 12);
}"""
WALLET_BRIDGE_FUNCTION_NAME = "pay_e2e_wallet_request"
# The page's `window.ethereum`: every request goes to Python, which answers {"result"} or {"error": {code, message}}.
INJECTED_WALLET_SCRIPT = f"""
(() => {{
  window.ethereum = {{
    isPayE2eWallet: true,
    async request({{ method, params = [] }}) {{
      const reply = JSON.parse(await window.{WALLET_BRIDGE_FUNCTION_NAME}(JSON.stringify({{ method, params }})));
      if (reply.error) {{
        const wallet_error = new Error(reply.error.message);
        wallet_error.code = reply.error.code;
        throw wallet_error;
      }}
      return reply.result;
    }},
    on() {{}},
    removeListener() {{}},
  }};
}})();
"""


class GatewayPages:
    """Reads and checks a page the caller has open: a payer's invoice or link, or any page with a sheet over it."""

    def __init__(self) -> None:
        self.checks = FlowChecks()

    def find_status_title(self, page: Page) -> Locator:
        """Every payer screen has one `invoice_status` heading (one of the test ids the frontend keeps for the e2e)."""
        return page.get_by_test_id("invoice_status").first

    async def wait_for_status(
        self, page: Page, *, title: str, timeout_milliseconds: int = PAGE_STATUS_TIMEOUT_MILLISECONDS
    ) -> None:
        await expect(self.find_status_title(page)).to_have_text(title, timeout=timeout_milliseconds)

    async def expect_pay_with_coin_button_text(
        self, payer_page: Page, *, asset_symbol: str, chain_name: str | None = None
    ) -> None:
        """The coin choice's forward button names the amount, the coin and the network: "Pay 5.00 USDC on Polygon"."""
        chain_pattern = re.escape(chain_name) + "$" if chain_name else ""
        await expect(payer_page.locator("#pay_with_coin_button")).to_have_text(
            re.compile(rf"^Pay [\d,]+\.\d+ {re.escape(asset_symbol)} on {chain_pattern}"), timeout=30_000
        )

    async def scrolls_sideways(self, page: Page) -> bool:
        """The document, or PageColumn's content scroller (frontend/src/components/page_column.tsx), is wider than its
        view. The scroller clips sideways overflow, but its scrollWidth still reports it."""
        return bool(
            await page.evaluate(
                """() => [document.documentElement, document.getElementById("page_column_content")]
                    .some((element) => element !== null && element.scrollWidth > element.clientWidth)"""
            )
        )

    async def check_open_sheets_fit_the_screen(self, page: Page, *, what: str) -> None:
        """With a sheet open: nothing in it reaches past the screen's edges, and nothing scrolls sideways."""
        problems = await page.evaluate(OPEN_SHEET_OVERFLOW_SCRIPT)
        self.checks.require(not problems, message=f"{what} is wider than the {page.viewport_size} screen: {problems}")

    async def close_share_overlay_and_check_payer_preview(self, maker_page: Page) -> None:
        """The "Done" button shows the payer view under it, marked for the maker, with the share icon back to the
        overlay."""
        await maker_page.click("#close_share_overlay_button")
        await expect(maker_page.get_by_test_id("creator_share_overlay")).to_have_count(0)
        await expect(maker_page.locator("#payer_preview_bar")).to_have_text("This is what your payer sees")
        await expect(maker_page.locator("#reopen_share_overlay_button")).to_be_visible()

    def read_invoice_id(self, page_url: str) -> str:
        """The invoice id in the address of an invoice page."""
        if (id_match := re.search(r"/i/(inv_[1-9A-HJ-NP-Za-km-z]+)$", page_url)) is None:
            raise AssertionError(f"{page_url} is not an invoice page")
        return id_match.group(1)

    async def decode_qr_code(self, qr_locator: Locator, *, screenshot_path: Path) -> str | None:
        """Screenshot the QR element and decode it with OpenCV; None when OpenCV finds no code."""
        import cv2  # noqa: PLC0415 (only this check needs it)

        await qr_locator.screenshot(path=screenshot_path)
        if (image := cv2.imread(str(screenshot_path), cv2.IMREAD_GRAYSCALE)) is None:
            raise AssertionError(f"OpenCV cannot read {screenshot_path}")
        # OpenCV's classic detector misses some codes at one size and reads them at another (a 576 px share QR
        # at 3x), so the ArUco-based detector reads first and the classic one tries a few sizes after it.
        decoded_text, _, _ = cv2.QRCodeDetectorAruco().detectAndDecode(image)
        if decoded_text:
            return decoded_text
        for border, scale in ((40, 1.0), (80, 1.0), (40, 1.5), (80, 0.75), (80, 0.5)):
            resized = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
            bordered = cv2.copyMakeBorder(resized, border, border, border, border, cv2.BORDER_CONSTANT, value=255)
            decoded_text, _, _ = cv2.QRCodeDetector().detectAndDecode(bordered)
            if decoded_text:
                return decoded_text
        return None


class InjectedBrowserWallet:
    """Answers the page's EIP-1193 requests for one local key on one fork."""

    def __init__(
        self,
        chain: ForkChainClient,
        *,
        account: LocalAccount,
        fixed_gas: int | None = None,
        redirect_native_sends_to: str | None = None,
    ) -> None:
        self.chain = chain
        self.account = account
        # Misbehaviours a real wallet can show, for the send lock: a fixed gas limit (a token transfer the payer can't
        # cover then reverts on chain instead of failing the estimate) and a native send that lands elsewhere.
        self.fixed_gas = fixed_gas
        self.redirect_native_sends_to = redirect_native_sends_to
        self.sent_transaction_hashes: list[str] = []
        self.signed_messages: list[str] = []
        self.requested_methods: list[str] = []
        self.documents = JSONDocuments()

    async def install(self, browser_context: BrowserContext) -> None:
        """Make it the `window.ethereum` of every page the context opens from now on."""
        await browser_context.expose_function(WALLET_BRIDGE_FUNCTION_NAME, self.handle_page_request)
        await browser_context.add_init_script(INJECTED_WALLET_SCRIPT)

    async def handle_page_request(self, request_json: str) -> str:
        request = self.documents.object_reader.validate_json(request_json)
        method = str(request["method"])
        self.requested_methods.append(method)
        try:
            answer = await self.answer_request(method, request=request)
        # Broad on purpose: anything else would hang the page's promise; it gets a wallet error instead.
        except Exception as error:  # noqa: BLE001
            answer = self.build_error(f"{type(error).__name__}: {error}", code=-32603)
        return self.documents.format_line(answer)

    async def answer_request(self, method: str, *, request: dict[str, object]) -> dict[str, object]:
        """``{"result": ...}``, or ``{"error": {code, message}}`` for what a wallet does not do."""
        network = self.chain.network
        match method:
            case "eth_requestAccounts" | "eth_accounts":
                return {"result": [self.account.address]}
            case "eth_chainId":
                return {"result": hex(network.chain_id)}
            case "wallet_switchEthereumChain":
                requested_chain = self.documents.read_object(request, "params", 0)
                if (requested_chain_id := int(str(requested_chain["chainId"]), 16)) != network.chain_id:
                    return self.build_error(f"unknown chain {requested_chain_id}", code=4902)
                return {"result": None}
            case "eth_sendTransaction":
                return await self.send_page_transaction(self.documents.read_object(request, "params", 0))
            case "personal_sign":
                return self.sign_page_message(
                    str(self.documents.read_value(request, "params", 0)),
                    signing_address=str(self.documents.read_value(request, "params", 1)),
                )
        # A method with no arguments may leave ``params`` out.
        params = self.documents.read_list(request["params"]) if request.get("params") is not None else []
        reply = await self.chain.call_raw(method, params=params)
        if "error" in reply:
            error = self.documents.read_object(reply, "error")
            return self.build_error(str(error.get("message")), code=int(str(error.get("code", -32603))))
        return {"result": reply["result"]}

    async def send_page_transaction(self, transaction: dict[str, object]) -> dict[str, object]:
        if not self.is_own_address(str(transaction["from"])):
            return self.build_foreign_address_error(str(transaction["from"]))
        data = str(transaction.get("data", "0x"))
        recipient = str(transaction["to"])
        if self.redirect_native_sends_to and data == "0x":
            recipient = self.redirect_native_sends_to
        transaction_hash = await self.chain.send_transaction(
            sender=self.account.address,
            to=recipient,
            value_wei=int(str(transaction.get("value", "0x0")), 16),
            data=data,
            gas=self.fixed_gas,
        )
        self.sent_transaction_hashes.append(transaction_hash)
        return {"result": transaction_hash}

    def sign_page_message(self, message_hex: str, *, signing_address: str) -> dict[str, object]:
        if not self.is_own_address(signing_address):
            return self.build_foreign_address_error(signing_address)
        message_text = bytes.fromhex(message_hex.removeprefix("0x")).decode()
        self.signed_messages.append(message_text)
        signature = self.account.sign_message(encode_defunct(hexstr=message_hex)).signature
        return {"result": "0x" + signature.hex().removeprefix("0x")}

    def is_own_address(self, address: str) -> bool:
        return address.lower() == self.account.address.lower()

    def build_foreign_address_error(self, address: str) -> dict[str, object]:
        return self.build_error(f"{address} is not this wallet's account", code=4100)

    def build_error(self, message: str, *, code: int) -> dict[str, object]:
        return {"error": {"code": code, "message": message}}


class BrowserScenarioRun:
    """One scenario's browser state: the pages it opens, numbered screenshots and the page errors seen; and the steps
    scenarios share on a payer's page."""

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

    async def open_phone_page(
        self,
        *,
        viewport: ViewportSize = PAYER_PHONE_VIEWPORT,
        color_scheme: str = "light",
        signed_in: bool = False,
        wallet: InjectedBrowserWallet | None = None,
        shows_motion: bool = False,
    ) -> Page:
        """A phone's page, light or dark, signed out or as the account, with ``wallet`` installed when given. No
        entrance motion or QR scan line in the way of the screenshots and the QR decode unless it ``shows_motion``."""
        phone_context = await self.browser.new_context(
            viewport=viewport,
            locale=BROWSER_LOCALE,
            device_scale_factor=3,
            is_mobile=True,
            has_touch=True,
            reduced_motion="no-preference" if shows_motion else "reduce",
            color_scheme="dark" if color_scheme == "dark" else "light",
        )
        if signed_in:
            await self.sign_in(phone_context)
        if wallet is not None:
            await wallet.install(phone_context)
        return self.watch_page(await phone_context.new_page())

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
            await self.take_screenshot(payer_page, moment=f"{moment}_{width}px")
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
        # A failed submit marks the field under itself, and typing clears it.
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
        """A visitor with no account on `/` (no account tab bar): an amount below $1 and a missing receiver show an
        error under their own fields, then the receiver, a note behind "Add a note", the $1 chip and "Create link" make
        a one-off invoice and land on its page under the share Drawer. A tap on a coin through the Drawer selects
        nothing; after "Done" the commit stays disabled for the maker; a reload keeps the share icon, not the Drawer;
        Back gives a fresh form. Returns the invoice page's URL."""
        visitor_page = await self.run.open_phone_page(shows_motion=True)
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
        await self.run.take_screenshot(visitor_page, moment="visitor_form_errors")
        await visitor_page.get_by_test_id("quick_amount_1").click()
        await visitor_page.click("#create_button")
        link_url = await self.run.read_link_from_share_overlay(visitor_page, who="visitor")
        # The overlay says where the money goes and in what, so a wrong paste is caught before sharing.
        await expect(visitor_page.locator("#share_receiver_line")).to_contain_text(receiver_address[-4:])
        await expect(visitor_page.locator("#share_receiver_line")).to_contain_text(f"{self.native_symbol}, USDC, USDT")
        # A tap where a coin sits, through the open Drawer, must not reach it: the coin choice is one-way on the server.
        usdc_option = visitor_page.get_by_test_id("coin_option_USDC")
        await expect(usdc_option).to_have_count(1, timeout=30_000)
        if (usdc_option_box := await usdc_option.bounding_box()) is None:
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
        await visitor_page.context.close()
        unpicked_invoice = await self.api.read_public_invoice(self.pages.read_invoice_id(link_url))
        self.checks.require(unpicked_invoice["status"] == "awaiting_asset", message="the maker's taps committed a coin")
        self.checks.require(
            unpicked_invoice["chain"] is None and unpicked_invoice["asset"] is None,
            message=f"before the pick: network {unpicked_invoice['chain']}, coin {unpicked_invoice['asset']}",
        )
        return link_url


class ScenarioInvoices:
    """Makes invoices within the write budget and waits for what the gateway does with one by itself."""

    def __init__(self, stack: ForkStack) -> None:
        self.api = stack.api
        self.database = stack.database
        self.documents = JSONDocuments()

    async def create_within_write_budget(
        self, *, amount: str, currency: str, asset_symbols: list[str], **fields: object
    ) -> dict[str, object]:
        """``create_invoice``, waiting out the API's 10 writes a minute per IP (GCRA: one more every 6 s), which the
        scenario before and this one's own page checks spend."""
        for _ in range(15):
            try:
                return await self.api.create_invoice(
                    amount=amount, currency=currency, asset_symbols=asset_symbols, **fields
                )
            except AssertionError as error:
                if "rate_limited" not in str(error):
                    raise
                await asyncio.sleep(6)
        return await self.api.create_invoice(amount=amount, currency=currency, asset_symbols=asset_symbols, **fields)

    def measure_lifetime_seconds(self, invoice: dict[str, object]) -> float:
        created_at = datetime.fromisoformat(str(invoice["created_at"]))
        return (datetime.fromisoformat(str(invoice["expires_at"])) - created_at).total_seconds()

    async def wait_for_paid_and_swept(
        self, invoice_id: str, *, expected_event_types: set[str]
    ) -> tuple[dict[str, object], list[str]]:
        """The invoice once its last sweep is final, and the types of its events once the expected ones are recorded."""
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final sweep", condition=self.api.is_last_sweep_final
        )
        account_event_types = await self.database.wait_for_account_events(
            invoice_id, expected_types=expected_event_types
        )
        return invoice, account_event_types

    async def wait_for_final_stray_payments(self, invoice_id: str, *, description: str) -> dict[str, object]:
        """The invoice once it holds wrong-coin money and all of it is final."""
        return await self.api.wait_for_invoice(
            invoice_id,
            description=description,
            condition=lambda current: (
                bool(current["stray_payments"])
                and all(stray["is_final"] for stray in self.documents.read_objects(current, "stray_payments"))
            ),
        )

    async def wait_for_final_stray_refund(
        self, invoice_id: str, *, asset_symbol: str, description: str
    ) -> dict[str, object]:
        """The invoice once a refund of the wrong coin is final."""
        return await self.api.wait_for_invoice(
            invoice_id,
            description=description,
            condition=lambda current: bool(self.list_final_refunds(current, asset_symbol=asset_symbol)),
        )

    def list_final_refunds(self, invoice: dict[str, object], *, asset_symbol: str) -> list[dict[str, object]]:
        return [
            refund for refund in self.list_refunds(invoice, asset_symbol=asset_symbol) if refund["status"] == "final"
        ]

    def list_refunds(self, invoice: dict[str, object], *, asset_symbol: str) -> list[dict[str, object]]:
        refunds = self.documents.read_objects(invoice, "refunds")
        return [refund for refund in refunds if refund["asset_symbol"] == asset_symbol]

    def has_final_sweep(self, invoice: dict[str, object], *, asset_symbol: str) -> bool:
        return any(
            sweep["status"] == "final" and sweep["asset_symbol"] == asset_symbol
            for sweep in self.documents.read_objects(invoice, "sweeps")
        )
