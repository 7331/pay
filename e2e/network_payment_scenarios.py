"""Mixed-network scenarios 3 and 4 (e2e/mixed_network_flow.py): an invoice paid and swept on the network picked."""

from browser_scenario_run import BrowserScenarioRun
from eth_account import Account
from eth_account.signers.local import LocalAccount
from flow_command import Scenarios
from fork_chains import ForkChain
from fork_stack import ForkStack
from gateway_pages import GatewayPages
from json_documents import JSONDocuments
from network_choice import NetworkChoice
from network_choice_pages import NetworkChoicePages
from playwright.async_api import Browser, expect

SLOWED_BLOCK_SECONDS = 10


class NetworkPaymentScenarios:
    """The payer picks a network on the page and pays there; nothing happens on the other one."""

    def __init__(self, stack: ForkStack, *, browser: Browser) -> None:
        self.stack = stack
        self.browser = browser
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.api = stack.api
        self.public_base_url = stack.addresses.public_base_url
        self.polygon = stack.chains.polygon
        self.arbitrum = stack.chains.arbitrum
        self.pages = GatewayPages()
        self.choice = NetworkChoice(stack)
        self.choice_pages = NetworkChoicePages(stack)
        self.documents = JSONDocuments()
        # Made here, so the stack's warm-up gives each the native coin on both networks (ForkStack.warm_fork_state).
        self.arbitrum_payer = stack.accounts.create()
        self.polygon_payer = stack.accounts.create()

    def scenarios(self) -> Scenarios:
        return {
            "scenario_visitor_invoice_paid_in_arbitrum_usdc_and_swept": (
                self.scenario_visitor_invoice_paid_in_arbitrum_usdc_and_swept
            ),
            "scenario_visitor_invoice_paid_in_polygon_usdc_and_swept": (
                self.scenario_visitor_invoice_paid_in_polygon_usdc_and_swept
            ),
        }

    async def scenario_visitor_invoice_paid_in_arbitrum_usdc_and_swept(self) -> dict[str, object]:
        """3. A visitor's `/` invoice, the payer picks Arbitrum USDC: confirming, paid, swept."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="arbitrum_pay")
        destination = Account.create().address
        link_url = await self.create_invoice_as_visitor_on_front_page(run, destination=destination)
        invoice = await self.api.read_public_invoice(self.pages.read_invoice_id(link_url))
        pairs = self.choice.list_offered_pairs(invoice)
        self.checks.require(
            (self.polygon.chain_key, "USDC") in pairs and (self.arbitrum.chain_key, "USDC") in pairs,
            message=f"offered {pairs}",
        )
        return await self.pay_invoice_through_the_payer_page(
            run,
            chain=self.arbitrum,
            other_chain=self.polygon,
            payer=self.arbitrum_payer,
            link_url=link_url,
            destination=destination,
            slows_the_chain=True,
        )

    async def scenario_visitor_invoice_paid_in_polygon_usdc_and_swept(self) -> dict[str, object]:
        """4. The same invoice kind, the payer picks Polygon USDC: paid, swept."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="polygon_pay")
        destination = Account.create().address
        invoice = await self.choice.create_public_invoice(
            destination=destination,
            note="Mixed e2e: Polygon pick",
            accepted_assets={self.polygon.chain_key: ["USDC", "POL"], self.arbitrum.chain_key: ["USDC", "ETH"]},
        )
        return await self.pay_invoice_through_the_payer_page(
            run,
            chain=self.polygon,
            other_chain=self.arbitrum,
            payer=self.polygon_payer,
            link_url=str(invoice["url"]),
            destination=destination,
            slows_the_chain=False,
        )

    async def create_invoice_as_visitor_on_front_page(self, run: BrowserScenarioRun, *, destination: str) -> str:
        """A signed-out visitor on `/` at phone width: the receiver, the $5 chip and "Create link" with both networks
        ticked as they come; returns the invoice's link from the share overlay."""
        visitor_page = await run.open_phone_page()
        await visitor_page.goto(f"{self.public_base_url}/")
        await expect(visitor_page.locator("#account_sheet_trigger")).to_have_text("Sign in")
        await expect(visitor_page.locator("#create_button")).to_be_enabled()
        await self.choice_pages.expect_both_networks_offered(visitor_page)
        await visitor_page.get_by_test_id("quick_amount_5").click()
        await visitor_page.fill("#receiver_address_input", destination)
        await self.choice_pages.check_phone_page_fits(visitor_page, description="the front page")
        await run.take_screenshot(visitor_page, moment="visitor_front_page_two_networks")
        await visitor_page.click("#create_button")
        link_url = await run.read_link_from_share_overlay(visitor_page, who="visitor")
        await visitor_page.context.close()
        return link_url

    async def pay_invoice_through_the_payer_page(
        self,
        run: BrowserScenarioRun,
        *,
        chain: ForkChain,
        other_chain: ForkChain,
        payer: LocalAccount,
        link_url: str,
        destination: str,
        slows_the_chain: bool,
    ) -> dict[str, object]:
        """A payer on `/i/...` at 390 px: both networks' USDC side by side with no address, the pick, the forward
        button, the send screen, a USDC transfer on ``chain`` ("Confirming" then "Paid"), the final sweep on ``chain``
        only."""
        invoice_id = self.pages.read_invoice_id(link_url)
        await self.choice.check_nothing_to_pay_to_before_the_pick(await self.api.read_public_invoice(invoice_id))
        payer_page = await run.open_phone_page()
        await payer_page.goto(link_url)
        await self.pages.wait_for_status(payer_page, title="Choose how to pay", timeout_milliseconds=30_000)
        await self.choice_pages.check_network_rows_side_by_side(payer_page, symbol="USDC")
        self.checks.require(
            await payer_page.get_by_test_id("invoice_deposit_address").count() == 0,
            message="an address shows before the pick",
        )
        await self.choice_pages.check_phone_page_fits(payer_page, description="the coin choice")
        await run.take_screenshot(payer_page, moment=f"{chain.name}_choice_two_networks")
        await self.choice_pages.pick_row_and_check_forward_button(payer_page, chain=chain, asset_symbol="USDC")
        await self.choice_pages.check_phone_page_fits(payer_page, description="the picked coin")
        await run.take_screenshot(payer_page, moment=f"{chain.name}_picked_forward_button")
        deposit_address = await self.choice_pages.commit_pick_and_read_deposit(payer_page)
        invoice = await self.api.read_public_invoice(invoice_id)
        self.checks.require(
            deposit_address == invoice["deposit_address"],
            message=f"page {deposit_address}, API {invoice['deposit_address']}",
        )
        self.checks.require(
            self.documents.read_value(invoice, "chain", "id") == chain.chain_key,
            message=f"picked chain {invoice['chain']}",
        )
        self.checks.require(
            (await self.choice.read_invoice_row(invoice_id))["chain_key"] == chain.chain_key,
            message="stored chain after the pick",
        )
        await self.choice_pages.check_phone_page_fits(payer_page, description="the send screen")
        await run.take_screenshot(payer_page, moment=f"{chain.name}_send_screen")
        base_units = self.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
        self.checks.require(
            base_units == 5 * self.network.usdc_base_units, message=f"a $5 USDC invoice asks {base_units} base units"
        )
        await self.stack.clients[chain.chain_key].fund_with_usdc(payer.address, base_units=base_units)
        try:
            if slows_the_chain:
                # Blocks every few seconds: the payment is mined, seen at `latest`, and final two blocks later.
                await self.stack.clients[chain.chain_key].call("evm_setIntervalMining", SLOWED_BLOCK_SECONDS)
            payment_hash = await self.stack.clients[chain.chain_key].send_transaction(
                sender=payer.address,
                to=chain.usdc_address,
                data=self.chain.build_erc20_transfer_data(deposit_address, base_units=base_units),
            )
            if slows_the_chain:
                await self.pages.wait_for_status(payer_page, title="Confirming", timeout_milliseconds=60_000)
                await expect(payer_page.get_by_test_id("invoice_confirming_amount")).to_contain_text("USDC received")
                await self.choice_pages.check_phone_page_fits(payer_page, description="the confirming screen")
                await run.take_screenshot(payer_page, moment=f"{chain.name}_confirming")
        finally:
            await self.stack.clients[chain.chain_key].resume_mining()
        await self.stack.clients[chain.chain_key].wait_for_receipt(payment_hash)
        await self.pages.wait_for_status(payer_page, title="Paid", timeout_milliseconds=90_000)
        await self.choice_pages.check_phone_page_fits(payer_page, description="the paid screen")
        await run.take_screenshot(payer_page, moment=f"{chain.name}_paid")
        await payer_page.context.close()
        proof = await self.check_paid_and_swept_on(
            invoice_id, chain=chain, other_chain=other_chain, destination=destination, payment_hash=payment_hash
        )
        run.check_no_page_errors()
        return {**proof, "deposit_address": deposit_address, "screenshots": run.screenshot_paths}

    async def check_paid_and_swept_on(
        self, invoice_id: str, *, chain: ForkChain, other_chain: ForkChain, destination: str, payment_hash: str
    ) -> dict[str, object]:
        """The invoice is paid with one final sweep on ``chain``: the destination holds the amount there and nothing on
        the other network, and both the payment's and the sweep's transactions succeeded on ``chain`` only."""
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final sweep", condition=self.api.is_last_sweep_final, signed_out=True
        )
        self.checks.require(invoice["status"] == "paid", message=f"{invoice_id} status {invoice['status']}")
        self.checks.require(
            self.documents.read_value(invoice, "chain", "id") == chain.chain_key,
            message=f"{invoice_id} chain {invoice['chain']}",
        )
        amount_base_units = self.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
        destination_balance = await self.stack.clients[chain.chain_key].read_usdc_balance(destination)
        self.checks.require(
            destination_balance == amount_base_units, message=f"destination holds {destination_balance} on {chain.name}"
        )
        other_balance = await self.stack.clients[other_chain.chain_key].read_usdc_balance(destination)
        self.checks.require(other_balance == 0, message=f"destination holds {other_balance} on {other_chain.name}")
        sweep_hash = str(self.documents.read_value(invoice, "sweeps", -1, "transaction_hash"))
        await self.check_transaction_succeeded_only_on(payment_hash, chain=chain, other_chain=other_chain)
        await self.check_transaction_succeeded_only_on(sweep_hash, chain=chain, other_chain=other_chain)
        self.stack.log.write(
            "paid_and_swept",
            invoice_id=invoice_id,
            chain=chain.chain_key,
            payment_hash=payment_hash,
            sweep_hash=sweep_hash,
            destination_base_units=destination_balance,
        )
        return {"invoice_id": invoice_id, "chain": chain.chain_key, "payment_tx": payment_hash, "sweep_tx": sweep_hash,
                "sweep_status": "0x1", "destination_usdc_base_units": destination_balance}  # fmt: skip

    async def check_transaction_succeeded_only_on(
        self, transaction_hash: str, *, chain: ForkChain, other_chain: ForkChain
    ) -> None:
        status = await self.read_transaction_status(transaction_hash, chain=chain)
        self.checks.require(status == "0x1", message=f"{transaction_hash} on {chain.name}: status {status}")
        other_status = await self.read_transaction_status(transaction_hash, chain=other_chain)
        self.checks.require(
            other_status is None, message=f"{transaction_hash} also exists on {other_chain.name}: status {other_status}"
        )

    async def read_transaction_status(self, transaction_hash: str, *, chain: ForkChain) -> str | None:
        """The receipt's status ("0x1" or "0x0"); None where the network has no such mined transaction."""
        match await self.stack.clients[chain.chain_key].call("eth_getTransactionReceipt", transaction_hash):
            case dict() as receipt:
                return str(receipt["status"])
        return None
