"""The coin and network choice on the pages of a two-network stack, at phone width."""

from browser_scenario_run import PAYER_PHONE_VIEWPORT
from fork_chains import ForkChain
from fork_stack import ForkStack
from gateway_pages import GatewayPages
from playwright.async_api import Page, expect


class NetworkChoicePages:
    """Reads, taps and checks a page the caller has open."""

    def __init__(self, stack: ForkStack) -> None:
        self.checks = stack.checks
        self.polygon = stack.chains.polygon
        self.arbitrum = stack.chains.arbitrum
        self.pages = GatewayPages()

    async def check_phone_page_fits(self, page: Page, *, description: str) -> None:
        self.checks.require(
            page.viewport_size == PAYER_PHONE_VIEWPORT, message=f"{description}: viewport {page.viewport_size}"
        )
        self.checks.require(
            not await self.pages.scrolls_sideways(page), message=f"{description} scrolls sideways at 390 px"
        )

    async def check_network_rows_side_by_side(self, payer_page: Page, *, symbol: str) -> None:
        """The same coin on both networks: two rows, one beside the other, each labelled with its network."""
        await expect(payer_page.get_by_text(f"{symbol} · {self.polygon.display_name}", exact=True)).to_be_visible(
            timeout=30_000
        )
        await expect(payer_page.get_by_text(f"{symbol} · {self.arbitrum.display_name}", exact=True)).to_be_visible()
        row_keys = await self.list_coin_rows(payer_page)
        positions = [
            row_keys.index(f"coin_option_{symbol}_{chain.chain_key}") for chain in (self.polygon, self.arbitrum)
        ]
        self.checks.require(
            abs(positions[0] - positions[1]) == 1, message=f"the {symbol} rows are not adjacent: {row_keys}"
        )

    async def list_coin_rows(self, payer_page: Page) -> list[str]:
        """The test ids of the coin choice's rows, from the top."""
        return await payer_page.locator('[data-testid^="coin_option_"]').evaluate_all(
            "rows => rows.map(row => row.dataset.testid)"
        )

    async def pick_row_and_check_forward_button(self, payer_page: Page, *, chain: ForkChain, asset_symbol: str) -> None:
        """Tap a coin row: the forward button names the coin and the network, and no address or QR is on the page
        yet."""
        await payer_page.get_by_test_id(f"coin_option_{asset_symbol}_{chain.chain_key}").click()
        await self.pages.expect_pay_with_coin_button_text(
            payer_page, asset_symbol=asset_symbol, chain_name=chain.display_name
        )
        self.checks.require(
            await payer_page.get_by_test_id("invoice_deposit_address").count() == 0
            and await payer_page.get_by_test_id("invoice_qr").count() == 0,
            message="the address or QR shows before the forward tap",
        )

    async def commit_pick_and_read_deposit(self, payer_page: Page) -> str:
        """The forward tap (the payer's confirmation of coin and network), then the send screen's deposit address."""
        await payer_page.click("#pay_with_coin_button")
        await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        return str(await payer_page.get_by_test_id("invoice_deposit_address").text_content()).strip()

    async def expect_both_networks_offered(self, maker_page: Page) -> None:
        """The summary under `/`'s form names both networks."""
        networks_summary = maker_page.locator("#accepted_networks_summary")
        await expect(networks_summary).to_contain_text(self.polygon.display_name)
        await expect(networks_summary).to_contain_text(self.arbitrum.display_name)
