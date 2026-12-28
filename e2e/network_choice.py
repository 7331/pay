"""The payer's choice of coin and network on a two-network stack, as the API, the database and the pages at phone width
have it."""

from decimal import Decimal
import re

from browser_pages import PAYER_PHONE_VIEWPORT, GatewayPages
from fork_chains import ForkChain
from fork_stack import ForkStack
import httpx
from json_documents import JSONDocuments
from playwright.async_api import Page, expect


class NetworkChoice:
    """Makes invoices that offer both networks, reads what they offer and picks one."""

    def __init__(self, stack: ForkStack) -> None:
        self.stack = stack
        self.checks = stack.checks
        self.api = stack.api
        self.database = stack.database
        self.documents = JSONDocuments()

    def list_offered_pairs(self, invoice_or_link: dict[str, object]) -> list[tuple[str, str]]:
        """(chain key, coin symbol) of every payment option, in the order the API gave them."""
        return [
            (
                str(self.documents.read_value(option, "chain", "id")),
                str(self.documents.read_value(option, "asset", "symbol")),
            )
            for option in self.read_payment_options(invoice_or_link)
        ]

    def read_option_amount(self, invoice_or_link: dict[str, object], *, chain: ForkChain, asset_symbol: str) -> Decimal:
        for option in self.documents.read_objects(invoice_or_link, "payment_options"):
            if (
                self.documents.read_value(option, "chain", "id") == chain.chain_key
                and self.documents.read_value(option, "asset", "symbol") == asset_symbol
            ):
                self.checks.require(
                    option["amount"] is not None, message=f"{asset_symbol} on {chain.chain_key} has no amount"
                )
                return Decimal(str(option["amount"]))
        raise AssertionError(f"no option {asset_symbol} on {chain.chain_key}")

    def read_payment_options(self, invoice_or_link: dict[str, object]) -> list[dict[str, object]]:
        match invoice_or_link["payment_options"]:
            case list() as options:
                return self.documents.read_objects(options)
            case options:
                raise AssertionError(f"payment_options is {options!r}")

    async def create_public_invoice(
        self, *, destination: str, accepted_assets: dict[str, list[str]], price_amount: str = "5", note: str = ""
    ) -> dict[str, object]:
        """What `/` posts signed out: a USD amount on both networks with the maker's exact coins on each."""
        reply = await self.stack.http_client.post(
            f"{self.api.url}/public/invoices",
            json={
                "price": {"amount": price_amount, "currency": "USD"},
                "destination_address": destination,
                "note": note,
                "accepted_assets": accepted_assets,
            },
        )
        self.checks.require(reply.status_code == 201, message=f"public invoice: {reply.status_code} {reply.text}")
        return reply.json()

    async def check_nothing_to_pay_to_before_the_pick(self, invoice: dict[str, object]) -> None:
        """No network, address, payment URI or QR until the payer's one tap names the coin and the network."""
        invoice_id = str(invoice["id"])
        self.checks.require(invoice["status"] == "awaiting_asset", message=f"new invoice status {invoice['status']}")
        self.checks.require(
            invoice["deposit_address"] is None and invoice["payment_uri"] is None,
            message="an address shows before the pick",
        )
        self.checks.require(invoice["asset"] is None, message=f"an asset shows before the pick: {invoice['asset']}")
        self.checks.require(invoice["chain"] is None, message=f"a network shows before the pick: {invoice['chain']}")
        self.checks.require(bool(invoice["payment_options"]), message="no payment option is offered before the pick")
        row = await self.read_invoice_row(invoice_id)
        self.checks.require(
            row["deposit_address"] == "",
            message=f"the database holds a deposit {row['deposit_address']} before the pick",
        )
        qr_reply = await self.stack.http_client.get(f"{self.api.url}/public/invoices/{invoice_id}/qr.svg")
        self.checks.require(
            qr_reply.status_code == 400, message=f"a QR before the pick answered {qr_reply.status_code}"
        )

    async def read_invoice_row(self, invoice_id: str) -> dict[str, str]:
        if not re.fullmatch(r"inv_[0-9A-Za-z]+", invoice_id):
            raise AssertionError(f"not an invoice id: {invoice_id!r}")
        row = await self.database.run_sql(
            f"SELECT chain_key, coalesce(asset_symbol, ''), coalesce(deposit_address, ''), status FROM invoices WHERE id = '{invoice_id}'",  # noqa: S608
        )
        chain_key, asset_symbol, deposit_address, status = row.split("|")
        return {
            "chain_key": chain_key,
            "asset_symbol": asset_symbol,
            "deposit_address": deposit_address,
            "status": status,
        }

    async def pick_pair(self, invoice_id: str, *, chain: ForkChain, asset_symbol: str = "USDC") -> httpx.Response:
        return await self.stack.http_client.post(
            f"{self.api.url}/public/invoices/{invoice_id}/payment-option",
            json={"asset_symbol": asset_symbol, "chain_id": chain.chain_key},
        )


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
