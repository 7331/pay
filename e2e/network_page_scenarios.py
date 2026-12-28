"""Mixed-network scenarios 2 to 7 (e2e/mixed_network_flow.py): the signed-in maker chooses networks on `/`, payers race
for one slot or one pick, and an invoice is paid and swept on the network picked."""

from decimal import Decimal
import re

from browser_pages import BrowserScenarioRun, GatewayPages
from eth_account import Account
from eth_account.signers.local import LocalAccount
from fork_chains import ForkChain
from fork_stack import ForkStack
from json_documents import JSONDocuments
from network_choice import NetworkChoice, NetworkChoicePages
from playwright.async_api import Browser, Locator, Page, Route, expect

COIN_TOGGLE_PREFIX = "accepted_coin_toggle_"
SLOWED_BLOCK_SECONDS = 10


class NetworkPageScenarios:
    """The coins ticked per network are what an invoice offers; one slot and one pick have one winner, whichever
    networks were asked for; the payer pays on the network picked and nothing happens on the other one."""

    def __init__(self, stack: ForkStack, *, browser: Browser) -> None:
        self.stack = stack
        self.browser = browser
        self.checks = stack.checks
        self.api = stack.api
        self.database = stack.database
        self.public_base_url = stack.addresses.public_base_url
        self.polygon = stack.chains.polygon
        self.arbitrum = stack.chains.arbitrum
        self.pages = GatewayPages()
        self.choice = NetworkChoice(stack)
        self.choice_pages = NetworkChoicePages(stack)
        self.documents = JSONDocuments()
        self.chain = stack.chain
        self.network = stack.chain.network
        # Made here, so the stack's warm-up gives each the native coin on both networks (ForkStack.warm_fork_state).
        self.arbitrum_payer = stack.accounts.create()
        self.polygon_payer = stack.accounts.create()

    async def scenario_quantity_one_link_races_two_networks_and_frees_the_slot_after_expiry(self) -> dict[str, object]:
        """A quantity-1 link, two payers on different networks, the slot held, then freed by a zero-pay expiry."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="link_race")
        destination = Account.create().address
        link_reply = await self.stack.http_client.post(
            f"{self.api.url}/payment-links",
            headers=self.api.account_headers,
            json={
                "price": {"amount": "5", "currency": "USD"},
                "accepted_assets": {self.polygon.chain_key: ["USDC"], self.arbitrum.chain_key: ["USDC"]},
                "quantity": 1,
                "destination_address": destination,
                "lifetime_seconds": 300,
                "note": "Mixed e2e: the last one",
            },
        )
        self.checks.require(
            link_reply.status_code == 201, message=f"payment link: {link_reply.status_code} {link_reply.text}"
        )
        link_id = str(link_reply.json()["id"])
        link_url = f"{self.public_base_url}/l/{link_id}"
        self.checks.require(
            sorted(self.choice.list_offered_pairs(link_reply.json()))
            == sorted([(self.polygon.chain_key, "USDC"), (self.arbitrum.chain_key, "USDC")]),
            message="the link's payment options",
        )

        slot_url = f"{self.api.url}/public/payment-links/{link_id}/invoices"
        replies = await self.api.post_at_once(
            [
                (slot_url, {"asset_symbol": "USDC", "chain_id": self.polygon.chain_key}),
                (slot_url, {"asset_symbol": "USDC", "chain_id": self.arbitrum.chain_key}),
            ]
        )
        statuses = [reply.status_code for reply in replies]
        self.stack.log.write("link_race", statuses=statuses, codes=[reply.json().get("detail") for reply in replies])
        self.checks.require(
            sorted(statuses) == [201, 400], message=f"two networks racing for the last slot answered {statuses}"
        )
        winning_reply = next(reply for reply in replies if reply.status_code == 201)
        losing_reply = next(reply for reply in replies if reply.status_code == 400)
        self.checks.require(
            losing_reply.json()["detail"] == "sold_out", message=f"the losing request: {losing_reply.text}"
        )
        holder_invoice_id = str(winning_reply.json()["id"])
        winning_chain = self.polygon if statuses[0] == 201 else self.arbitrum
        self.checks.require(
            self.documents.read_value(winning_reply.json(), "chain", "id") == winning_chain.chain_key,
            message=f"holder chain {winning_reply.json()['chain']}",
        )
        self.checks.require(
            (await self.choice.read_invoice_row(holder_invoice_id))["chain_key"] == winning_chain.chain_key,
            message="holder stored chain",
        )
        invoice_count = await self.database.run_sql(
            f"SELECT count(*) FROM invoices WHERE payment_link_id = '{link_id}'"  # noqa: S608
        )
        self.checks.require(invoice_count == "1", message=f"the link has {invoice_count} invoices, wanted 1")

        # The slot stays held while the holder's invoice is open and unpaid.
        held_link = await self.read_payment_link(link_id)
        self.checks.require(
            held_link["status"] == "all_taken" and held_link["slots_held"] == 1 and held_link["slots_left"] == 0,
            message=f"held link {held_link['status']} {held_link['slots_held']} {held_link['slots_left']}",
        )
        self.checks.require(held_link["paid_count"] == 0, message=f"paid_count {held_link['paid_count']}")
        for chain in (self.polygon, self.arbitrum):
            late_reply = await self.stack.http_client.post(
                slot_url, json={"asset_symbol": "USDC", "chain_id": chain.chain_key}
            )
            self.checks.require(
                late_reply.status_code == 400 and late_reply.json()["detail"] == "sold_out",
                message=f"{chain.name}: {late_reply.status_code}",
            )
        payer_page = await run.open_phone_page()
        await payer_page.goto(link_url)
        await expect(payer_page.get_by_test_id("payment_link_status")).to_have_text("All taken for now", timeout=30_000)
        self.checks.require(
            await payer_page.locator('[data-testid^="coin_option_"]').count() == 0,
            message="an all-taken link shows coins",
        )
        await self.choice_pages.check_phone_page_fits(payer_page, description="the all-taken link page")
        await run.take_screenshot(payer_page, moment="link_all_taken")

        # Zero-pay expiry frees it (the deadline moved like polygon_fork_flow's late scenario; the watcher expires it).
        await self.database.run_sql(
            f"UPDATE invoices SET expires_at = now() - interval '1 day' WHERE id = '{holder_invoice_id}'"  # noqa: S608
        )
        expired_invoice = await self.api.wait_for_invoice(
            holder_invoice_id, description="expired", condition=lambda current: current["status"] == "expired"
        )
        self.checks.require(
            not expired_invoice["has_late_payment"] and not expired_invoice["payments"],
            message="the holder's invoice saw money",
        )
        freed_link = await self.read_payment_link(link_id)
        self.checks.require(
            freed_link["status"] == "open" and freed_link["slots_held"] == 0 and freed_link["slots_left"] == 1,
            message=f"freed link {freed_link['status']} {freed_link['slots_held']} {freed_link['slots_left']}",
        )

        # A payer takes the freed slot in the browser, on Arbitrum: the tap names coin and network, then the address.
        await payer_page.reload()
        await expect(payer_page.get_by_test_id("payment_link_status")).to_have_text("Choose how to pay", timeout=30_000)
        await self.choice_pages.check_network_rows_side_by_side(payer_page, symbol="USDC")
        self.checks.require(
            await payer_page.get_by_test_id("invoice_deposit_address").count() == 0,
            message="a link page shows an address",
        )
        await self.choice_pages.check_phone_page_fits(payer_page, description="the freed link page")
        await self.choice_pages.pick_row_and_check_forward_button(payer_page, chain=self.arbitrum, asset_symbol="USDC")
        await run.take_screenshot(payer_page, moment="link_freed_arbitrum_picked")
        await payer_page.click("#pay_with_coin_button")
        await payer_page.wait_for_url(re.compile(r"/i/inv_"))
        await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)
        await self.choice_pages.check_phone_page_fits(payer_page, description="the taken slot's send screen")
        taken_invoice_id = self.pages.read_invoice_id(payer_page.url)
        taken_invoice = await self.api.read_invoice(taken_invoice_id)
        self.checks.require(
            self.documents.read_value(taken_invoice, "chain", "id") == self.arbitrum.chain_key,
            message=f"taken chain {taken_invoice['chain']}",
        )
        self.checks.require(
            taken_invoice["payment_link_id"] == link_id,
            message=f"taken invoice link {taken_invoice['payment_link_id']}",
        )
        self.checks.require(
            (await self.read_payment_link(link_id))["slots_held"] == 1, message="the freed slot was not taken"
        )
        await run.take_screenshot(payer_page, moment="link_freed_slot_taken_send_screen")
        await payer_page.context.close()
        run.check_no_page_errors()
        return {"link_id": link_id, "race_statuses": statuses, "holder_invoice": holder_invoice_id,
                "holder_chain": winning_chain.chain_key, "holder_final_status": expired_invoice["status"],
                "taken_invoice": taken_invoice_id, "screenshots": run.screenshot_paths}  # fmt: skip

    async def read_payment_link(self, link_id: str) -> dict[str, object]:
        reply = await self.stack.http_client.get(
            f"{self.api.url}/payment-links/{link_id}", headers=self.api.account_headers
        )
        reply.raise_for_status()
        return reply.json()

    async def scenario_pair_is_one_way_and_a_racing_second_pick_fails(self) -> dict[str, object]:
        """Two picks at once (API), then a stale second tab (browser)."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="pair_one_way")
        destination = Account.create().address
        accepted_assets = {self.polygon.chain_key: ["USDC"], self.arbitrum.chain_key: ["USDC"]}
        invoice = await self.choice.create_public_invoice(destination=destination, accepted_assets=accepted_assets)
        await self.choice.check_nothing_to_pay_to_before_the_pick(invoice)
        invoice_id = str(invoice["id"])
        payment_option_url = f"{self.api.url}/public/invoices/{invoice_id}/payment-option"
        replies = await self.api.post_at_once(
            [
                (payment_option_url, {"asset_symbol": "USDC", "chain_id": self.polygon.chain_key}),
                (payment_option_url, {"asset_symbol": "USDC", "chain_id": self.arbitrum.chain_key}),
            ]
        )
        statuses = [reply.status_code for reply in replies]
        self.stack.log.write("pick_race", statuses=statuses, codes=[reply.json().get("detail") for reply in replies])
        self.checks.require(sorted(statuses) == [200, 400], message=f"two picks at once answered {statuses}")
        losing_reply = next(reply for reply in replies if reply.status_code == 400)
        self.checks.require(
            losing_reply.json()["detail"] == "asset_already_picked", message=f"the losing pick: {losing_reply.text}"
        )
        winning_chain = self.polygon if statuses[0] == 200 else self.arbitrum
        losing_chain = self.arbitrum if winning_chain is self.polygon else self.polygon
        won = await self.api.read_public_invoice(invoice_id)
        self.checks.require(
            self.documents.read_value(won, "chain", "id") == winning_chain.chain_key,
            message=f"the invoice moved to {won['chain']}",
        )
        deposit_address = won["deposit_address"]
        self.checks.require(
            deposit_address is not None and won["status"] == "awaiting_payment",
            message=f"after the race {won['status']}",
        )
        for chain in (losing_chain, winning_chain):
            again = await self.choice.pick_pair(invoice_id, chain=chain)
            self.checks.require(
                again.status_code == 400 and again.json()["detail"] == "asset_already_picked",
                message=f"a repeat pick on {chain.name}: {again.status_code} {again.text}",
            )
        still = await self.choice.read_invoice_row(invoice_id)
        self.checks.require(
            still["chain_key"] == winning_chain.chain_key and still["deposit_address"] == deposit_address,
            message=f"row {still}",
        )

        # A tab that loaded the picker before the other one picked: its tap is an error and a reload shows one network
        # only.
        await self.stack.compose.forget_rate_limit_budgets()
        tab_invoice = await self.choice.create_public_invoice(destination=destination, accepted_assets=accepted_assets)
        tab_invoice_id = str(tab_invoice["id"])
        first_page, stale_page = await run.open_phone_page(), await run.open_phone_page()
        for page in (first_page, stale_page):
            await page.goto(str(tab_invoice["url"]))
            await self.pages.wait_for_status(page, title="Choose how to pay", timeout_milliseconds=30_000)
            await self.choice_pages.check_network_rows_side_by_side(page, symbol="USDC")
        # The stale tab's 3-second polls wait unanswered (its own requests, held in the browser), so it cannot learn of
        # the pick.
        held_polls: list[Route] = []
        await stale_page.route(f"**/api/v1/public/invoices/{tab_invoice_id}", lambda route: held_polls.append(route))
        await stale_page.wait_for_timeout(1_000)
        await self.choice_pages.pick_row_and_check_forward_button(first_page, chain=self.arbitrum, asset_symbol="USDC")
        await self.choice_pages.commit_pick_and_read_deposit(first_page)
        await self.choice_pages.pick_row_and_check_forward_button(stale_page, chain=self.polygon, asset_symbol="USDC")
        await stale_page.click("#pay_with_coin_button")
        await expect(stale_page.get_by_role("alert")).to_contain_text(
            "A coin was already picked for this invoice", timeout=30_000
        )
        self.checks.require(
            await stale_page.get_by_test_id("invoice_deposit_address").count() == 0,
            message="the tab that picked too late shows an address",
        )
        await run.take_screenshot(stale_page, moment="stale_tab_error")
        self.checks.require(
            self.documents.read_value(await self.api.read_public_invoice(tab_invoice_id), "chain", "id")
            == self.arbitrum.chain_key,
            message="tab race winner",
        )
        # Before unroute_all, which answers a held poll itself: continuing it after that raises "Route is already handled!".
        for held_poll in held_polls:
            await held_poll.continue_()
        await stale_page.unroute_all(behavior="ignoreErrors")
        await stale_page.reload()
        await self.pages.expect_pay_with_coin_button_text(
            stale_page, asset_symbol="USDC", chain_name=self.arbitrum.display_name
        )
        await expect(stale_page.get_by_test_id("coin_choice_footnote")).to_have_text(
            f"Send on {self.arbitrum.display_name} only."
        )
        self.checks.require(
            await stale_page.locator('[data-testid^="coin_option_"]').count() == 1,
            message="the reloaded tab still offers both networks",
        )
        self.checks.require(
            await stale_page.get_by_test_id("invoice_deposit_address").count() == 0,
            message="an address shows before the confirm tap",
        )
        await self.choice_pages.check_phone_page_fits(stale_page, description="the reloaded stale tab")
        await run.take_screenshot(stale_page, moment="stale_tab_reloaded_one_network")
        await first_page.context.close()
        await stale_page.context.close()
        self.check_no_page_errors_except_conflicts(run)
        return {"race_invoice": invoice_id, "race_statuses": statuses, "race_winner": winning_chain.chain_key,
                "tab_invoice": tab_invoice_id, "tab_winner": self.arbitrum.chain_key,
                "screenshots": run.screenshot_paths}  # fmt: skip

    def check_no_page_errors_except_conflicts(self, run: BrowserScenarioRun) -> None:
        """A pick that comes too late is a 400 the browser logs as a console error; any other page error fails the
        run."""
        unexpected = [error for error in run.page_errors if "status of 400" not in error]
        self.checks.require(not unexpected, message=f"the pages reported errors: {unexpected}")

    async def scenario_visitor_invoice_paid_in_arbitrum_usdc_and_swept(self) -> dict[str, object]:
        """A visitor's `/` invoice, the payer picks Arbitrum USDC: confirming, paid, swept."""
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
        """The same invoice kind, the payer picks Polygon USDC: paid, swept."""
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

    async def scenario_maker_ticks_coins_per_network_and_they_are_saved_exactly(self) -> dict[str, object]:
        """The signed-in maker's per-network ticks."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="maker_ticks")
        wanted = {self.polygon.chain_key: ["USDC", "USDC.e"], self.arbitrum.chain_key: ["ETH", "USDT"]}
        destination = Account.create().address
        account_page = await run.open_account_page()
        await account_page.goto(f"{self.public_base_url}/")
        await expect(account_page.locator("#account_sheet_trigger")).to_have_text(re.compile(r"^@"))
        await expect(account_page.locator("#create_button")).to_be_enabled()
        await self.choice_pages.expect_both_networks_offered(account_page)
        await self.tick_coins_per_network_in_the_accept_sheet(account_page, wanted_by_chain=wanted)
        expected_networks_summary = (
            f"{self.polygon.display_name}: USDC, USDC.e · {self.arbitrum.display_name}: ETH, USDT"
        )
        await expect(account_page.locator("#accepted_coins_summary")).to_have_text("USDC, USDC.e, ETH, USDT")
        await expect(account_page.locator("#accepted_networks_summary")).to_have_text(expected_networks_summary)
        await run.take_screenshot(account_page, moment="maker_ticks_set")
        await account_page.click("#change_receiver_address_button")
        await account_page.fill("#receiver_address_input", destination)
        await account_page.click("#create_button")
        link_url = await run.read_link_from_share_overlay(account_page, who="maker")
        await self.pages.close_share_overlay_and_check_payer_preview(account_page)
        invoice_id = self.pages.read_invoice_id(link_url)
        invoice = await self.api.read_invoice(invoice_id)
        expected_pairs = [
            (self.polygon.chain_key, "USDC"),
            (self.polygon.chain_key, "USDC.e"),
            (self.arbitrum.chain_key, "ETH"),
            (self.arbitrum.chain_key, "USDT"),
        ]
        self.checks.require(
            sorted(self.choice.list_offered_pairs(invoice)) == sorted(expected_pairs),
            message=f"offered {self.choice.list_offered_pairs(invoice)}",
        )
        session = (
            await self.stack.http_client.get(f"{self.api.url}/sessions/current", headers=self.api.account_headers)
        ).json()
        saved_assets = {
            chain_key: chain_settings["accepted_assets"]
            for chain_key, chain_settings in session["chain_settings"].items()
        }
        self.checks.require(saved_assets == wanted, message=f"saved coins {saved_assets}")
        # A new visit to `/` starts from what was saved.
        await account_page.goto(f"{self.public_base_url}/")
        await expect(account_page.locator("#accepted_coins_summary")).to_have_text(
            "USDC, USDC.e, ETH, USDT", timeout=30_000
        )
        await expect(account_page.locator("#accepted_networks_summary")).to_have_text(expected_networks_summary)
        await run.take_screenshot(account_page, moment="maker_ticks_after_reload")
        await account_page.context.close()
        payer_page = await run.open_phone_page()
        await payer_page.goto(link_url)
        await self.pages.wait_for_status(payer_page, title="Choose how to pay", timeout_milliseconds=30_000)
        row_keys = await self.choice_pages.list_coin_rows(payer_page)
        self.checks.require(
            sorted(row_keys) == sorted(f"coin_option_{symbol}_{chain_key}" for chain_key, symbol in expected_pairs),
            message=f"the payer's rows {row_keys}",
        )
        await self.choice_pages.check_phone_page_fits(payer_page, description="the maker's four-row choice")
        await run.take_screenshot(payer_page, moment="maker_ticks_payer_rows")
        await payer_page.context.close()
        run.check_no_page_errors()
        return {"invoice_id": invoice_id, "saved_assets_by_chain": saved_assets,
                "offered_pairs": self.choice.list_offered_pairs(invoice), "screenshots": run.screenshot_paths}  # fmt: skip

    async def scenario_coin_priced_usdc_maker_leaves_two_networks_then_switches_to_arbitrum(self) -> dict[str, object]:
        """Currency USDC takes the maker to one network; the maker moves it to Arbitrum and creates."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="coin_priced_switch")
        account_page = await run.open_account_page()
        await account_page.goto(f"{self.public_base_url}/")
        await expect(account_page.locator("#account_sheet_trigger")).to_have_text(re.compile(r"^@"))
        await expect(account_page.locator("#create_button")).to_be_enabled()
        await self.choice_pages.expect_both_networks_offered(account_page)
        await run.take_screenshot(account_page, moment="coin_priced_two_networks")
        await account_page.click("#invoice_options_button")
        await account_page.click("#currency_select")
        await account_page.get_by_role("option", name="USDC", exact=True).click()
        await account_page.click("#invoice_options_done_button")
        await expect(account_page.locator("#invoice_options_sheet")).to_have_count(0)
        # The coin-priced link names one network: the first that lists USDC.
        await expect(account_page.locator("#accepted_networks_summary")).to_have_text(f"on {self.polygon.display_name}")
        await expect(account_page.locator("#accepted_coins_summary")).to_have_text("USDC")
        await run.take_screenshot(account_page, moment="coin_priced_one_network")
        await account_page.click("#accepted_coins_button")
        polygon_toggle = account_page.get_by_test_id(f"accepted_network_toggle_{self.polygon.chain_key}")
        arbitrum_toggle = account_page.get_by_test_id(f"accepted_network_toggle_{self.arbitrum.chain_key}")
        await expect(polygon_toggle).to_have_attribute("aria-pressed", "true")
        await expect(arbitrum_toggle).to_have_attribute("aria-pressed", "false")
        await arbitrum_toggle.click()
        await expect(arbitrum_toggle).to_have_attribute("aria-pressed", "true")
        await expect(polygon_toggle).to_have_attribute("aria-pressed", "false")
        await account_page.click("#accepted_coins_done_button")
        await expect(account_page.locator("#accepted_networks_summary")).to_have_text(
            f"on {self.arbitrum.display_name}"
        )
        await expect(account_page.locator("#accepted_coins_summary")).to_have_text("USDC")
        await account_page.fill("#amount_input", "5")
        await run.take_screenshot(account_page, moment="coin_priced_arbitrum")
        await account_page.click("#create_button")
        link_url = await run.read_link_from_share_overlay(account_page, who="maker")
        invoice_id = self.pages.read_invoice_id(link_url)
        invoice = await self.api.read_invoice(invoice_id)
        self.checks.require(
            self.documents.read_value(invoice, "chain", "id") == self.arbitrum.chain_key,
            message=f"coin-priced invoice chain {invoice['chain']}",
        )
        self.checks.require(
            self.documents.read_value(invoice, "asset", "symbol") == "USDC",
            message=f"coin-priced invoice asset {invoice['asset']}",
        )
        self.checks.require(
            invoice["price"] == {"amount": "5", "currency": "USDC"},
            message=f"coin-priced invoice price {invoice['price']}",
        )
        # A coin-priced invoice may ask its amount only once the payer's tap starts the quote.
        self.checks.require(
            invoice["amount_due"] is None or Decimal(str(invoice["amount_due"])) == 5,
            message=f"coin-priced amount {invoice['amount_due']}",
        )
        self.checks.require(
            (await self.choice.read_invoice_row(invoice_id))["chain_key"] == self.arbitrum.chain_key,
            message="coin-priced stored chain",
        )
        await account_page.context.close()
        run.check_no_page_errors()
        return {"invoice_id": invoice_id, "chain": self.arbitrum.chain_key, "status": invoice["status"],
                "screenshots": run.screenshot_paths}  # fmt: skip

    async def tick_coins_per_network_in_the_accept_sheet(
        self, account_page: Page, *, wanted_by_chain: dict[str, list[str]]
    ) -> None:
        """Each network's coins ticked exactly as given: wanted ones first, then the rest off (one coin always
        stays)."""
        await account_page.click("#accepted_coins_button")
        await expect(account_page.locator("#accepted_coins_sheet")).to_be_visible()
        for wanted in (True, False):
            for chain_key, wanted_symbols in wanted_by_chain.items():
                for coin_toggle in await self.list_coin_toggles(account_page, chain_key=chain_key):
                    symbol = await self.read_toggle_symbol(coin_toggle, chain_key=chain_key)
                    is_pressed = await coin_toggle.get_attribute("aria-pressed") == "true"
                    if (symbol in wanted_symbols) == wanted and is_pressed != wanted:
                        await coin_toggle.click()
        for chain_key, wanted_symbols in wanted_by_chain.items():
            ticked = [
                await self.read_toggle_symbol(coin_toggle, chain_key=chain_key)
                for coin_toggle in await self.list_coin_toggles(account_page, chain_key=chain_key)
                if await coin_toggle.get_attribute("aria-pressed") == "true"
            ]
            self.checks.require(
                sorted(ticked) == sorted(wanted_symbols),
                message=f"{chain_key} ticked {ticked}, wanted {wanted_symbols}",
            )
        await account_page.click("#accepted_coins_done_button")
        await expect(account_page.locator("#accepted_coins_sheet")).to_have_count(0)

    async def list_coin_toggles(self, account_page: Page, *, chain_key: str) -> list[Locator]:
        return await account_page.locator(f'[data-testid^="{COIN_TOGGLE_PREFIX}"][data-testid$="_{chain_key}"]').all()

    async def read_toggle_symbol(self, coin_toggle: Locator, *, chain_key: str) -> str:
        test_id = str(await coin_toggle.get_attribute("data-testid"))
        return test_id.removeprefix(COIN_TOGGLE_PREFIX).removesuffix(f"_{chain_key}")
