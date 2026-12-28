"""Mixed-network scenarios 2 and 5 (e2e/mixed_network_flow.py): two payers, or two tabs, on different networks at
once."""

import re

from browser_scenario_run import BrowserScenarioRun
from eth_account import Account
from flow_command import Scenarios
from fork_stack import ForkStack
from gateway_pages import GatewayPages
from json_documents import JSONDocuments
from network_choice import NetworkChoice
from network_choice_pages import NetworkChoicePages
from playwright.async_api import Browser, Route, expect


class NetworkRaceScenarios:
    """One slot and one pick have one winner, whichever networks the two asked for."""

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

    def scenarios(self) -> Scenarios:
        return {
            "scenario_quantity_one_link_races_two_networks_and_frees_the_slot_after_expiry": (
                self.scenario_quantity_one_link_races_two_networks_and_frees_the_slot_after_expiry
            ),
            "scenario_pair_is_one_way_and_a_racing_second_pick_fails": (
                self.scenario_pair_is_one_way_and_a_racing_second_pick_fails
            ),
        }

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
