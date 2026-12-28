"""What the gateway's pages show, for the flows that use them in a browser."""

from pathlib import Path
import re

from flow_checks import FlowChecks
from playwright.async_api import Locator, Page, expect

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
        id_match = re.search(r"/i/(inv_[1-9A-HJ-NP-Za-km-z]+)$", page_url)
        if id_match is None:
            raise AssertionError(f"{page_url} is not an invoice page")
        return id_match.group(1)

    async def decode_qr_code(self, qr_locator: Locator, *, screenshot_path: Path) -> str | None:
        """Screenshot the QR element and decode it with OpenCV; None when OpenCV finds no code."""
        import cv2  # noqa: PLC0415 (only this check needs it)

        await qr_locator.screenshot(path=screenshot_path)
        image = cv2.imread(str(screenshot_path), cv2.IMREAD_GRAYSCALE)
        if image is None:
            raise AssertionError(f"OpenCV cannot read {screenshot_path}")
        # OpenCV's classic detector misses some codes at one size and reads them at another (2026-10-09; a 576 px share QR
        # at 3x on 2026-10-14), so the ArUco-based detector reads first and the classic one tries a few sizes after it.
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
