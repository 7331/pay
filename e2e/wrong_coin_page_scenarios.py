"""Browser scenario 6 (e2e/browser_flow.py): money in a coin the invoice did not ask for."""

import asyncio
import re
import time

from browser_scenario_run import BrowserScenarioRun
from flow_command import Scenarios
from fork_stack import ForkStack
from gateway_pages import GatewayPages
from injected_browser_wallet import InjectedBrowserWallet
from json_documents import JSONDocuments
from payer_page_steps import PayerPageSteps
from playwright.async_api import Browser, expect
from scenario_invoices import ScenarioInvoices

# What each payer sends of the native coin to an invoice that takes USDC only.
STRAY_AMOUNT_TEXT = "50.25"


class WrongCoinPageScenarios:
    """The payer's page and the account's say what happens to wrong-coin money, and it goes where they say."""

    def __init__(self, stack: ForkStack, *, browser: Browser) -> None:
        self.stack = stack
        self.browser = browser
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.native_symbol = self.network.native_symbol
        self.api = stack.api
        self.database = stack.database
        self.public_base_url = stack.addresses.public_base_url
        self.pages = GatewayPages()
        self.documents = JSONDocuments()
        self.invoices = ScenarioInvoices(stack)
        # Made here, so the stack's warm-up gives each the native coin (ForkStack.warm_fork_state).
        self.wrong_coin_payer = stack.accounts.create()
        self.other_sellers_payer = stack.accounts.create()
        self.late_payer = stack.accounts.create()

    def scenarios(self) -> Scenarios:
        return {"scenario_wrong_coin_shown_and_sent_back": self.scenario_wrong_coin_shown_and_sent_back}

    async def scenario_wrong_coin_shown_and_sent_back(self) -> dict[str, object]:
        """6. INC-001: a 25 USD invoice in USDC only, to the operator's address; the payer sends 50.25 POL instead.
        Within seconds the payer page says so in a calm Alert, the invoice stays awaiting payment with nothing received;
        once final the POL goes back to the payer by itself, in full (the float pays the gas), and the account sees
        "Wrong coin received" on /activity with no button to press. Once the invoice expires the rescan sweeps the POL
        to the receiver, not flagged late, and the sweep shows with its coin. Then INC-001 as it happened: POL into a
        closed deposit is swept as late money, and the operator's `record-stray-payment-from-transaction` records it so
        it goes back by itself, once only. Last, an invoice to someone else's address: nothing goes back, the API
        refuses a refund, and both pages say the seller settles it."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="wrong_coin")
        steps = PayerPageSteps(run)
        payer_account = self.wrong_coin_payer
        destination = self.stack.operator_destination_address
        destination_balance_before = await self.chain.read_native_balance(destination)
        note = f"Browser e2e: 25 USDC, paid in {self.native_symbol}"
        invoice = await self.api.create_invoice(
            amount="25", currency="USD", asset_symbols=["USDC"], destination_address=destination, note=note
        )
        invoice_id = str(invoice["id"])
        wallet = InjectedBrowserWallet(self.chain, account=payer_account)
        payer_page = await steps.open_page(wallet)
        await payer_page.goto(f"{self.public_base_url}/i/{invoice_id}")
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await steps.confirm_coin_and_network(payer_page, asset_symbol="USDC")
        await expect(payer_page.get_by_test_id("invoice_crypto_symbol")).to_have_text("USDC")

        stray_wei = self.chain.to_base_units(STRAY_AMOUNT_TEXT, decimals=18)
        payer_balance_before_send = await self.chain.read_native_balance(payer_account.address)
        stray_transaction_hash = await self.chain.send_transaction(
            sender=payer_account.address, to=str(invoice["deposit_address"]), value_wei=stray_wei
        )
        sent_at = time.monotonic()
        receipt = await self.chain.wait_for_receipt(stray_transaction_hash)
        gas_paid_wei = int(receipt["gasUsed"], 16) * int(receipt["effectiveGasPrice"], 16)
        stray_line = payer_page.get_by_test_id("invoice_stray_payment_line")
        # The fork finalizes within seconds, so the refund may already be final by the first poll.
        await expect(stray_line).to_have_text(
            re.compile(
                rf"^We got {re.escape(STRAY_AMOUNT_TEXT)} {self.native_symbol}\. This link takes USDC only, so it(?:'s being| was) sent back "
                r"to the address it came from\.$"
            ),
            timeout=30_000,
        )
        seconds_until_shown = round(time.monotonic() - sent_at, 1)
        self.checks.require(seconds_until_shown <= 15, message=f"the wrong-coin Alert took {seconds_until_shown} s")
        self.checks.require(
            await self.pages.find_status_title(payer_page).inner_text() == "Awaiting payment",
            message="the wrong coin changed the payer screen",
        )
        self.checks.require(
            not await self.pages.scrolls_sideways(payer_page), message="the payer page scrolls sideways at 390 px"
        )
        await run.take_screenshot(payer_page, moment="payer_wrong_coin_alert")

        invoice = await self.invoices.wait_for_final_stray_payments(invoice_id, description="final stray payment")
        stray_payments = self.documents.read_objects(invoice, "stray_payments")
        self.checks.require(len(stray_payments) == 1, message=f"stray payments {stray_payments}")
        stray_payment = stray_payments[0]
        self.checks.require(
            stray_payment["asset_symbol"] == self.native_symbol
            and stray_payment["amount"] == STRAY_AMOUNT_TEXT
            and stray_payment["from_address"] == payer_account.address
            and stray_payment["transaction_hash"] == stray_transaction_hash
            and stray_payment["refund_handling"] == "automatic",
            message=f"stray payment {stray_payment}",
        )
        self.checks.require(
            invoice["status"] == "awaiting_payment" and invoice["amount_received"] == "0",
            message=f"the wrong coin counted: status {invoice['status']}, received {invoice['amount_received']}",
        )
        self.checks.require(
            not invoice["payments"] and not invoice["has_late_payment"], message=f"payments {invoice['payments']}"
        )

        # Back by itself once final: nobody presses anything.
        invoice = await self.invoices.wait_for_final_stray_refund(
            invoice_id, asset_symbol=self.native_symbol, description="final automatic stray refund"
        )
        stray_refund = self.invoices.find_final_refund(invoice, asset_symbol=self.native_symbol) or {}
        pol_refunds = self.invoices.list_refunds(invoice, asset_symbol=self.native_symbol)
        self.checks.require(len(pol_refunds) == 1, message=f"{self.native_symbol} refunds {pol_refunds}")
        payer_net_wei = await self.chain.read_native_balance(payer_account.address) - payer_balance_before_send
        self.checks.require(
            payer_net_wei == -gas_paid_wei,
            message=f"the payer is down {-payer_net_wei} wei, only its own gas {gas_paid_wei} expected",
        )
        self.checks.require(
            stray_refund["to_address"] == payer_account.address and stray_refund["amount"] == STRAY_AMOUNT_TEXT,
            message=f"stray refund {stray_refund}",
        )
        self.checks.require(
            invoice["status"] == "awaiting_payment" and invoice["amount_received"] == "0",
            message=f"the refund changed the invoice: {invoice['status']}, {invoice['amount_received']}",
        )
        await expect(stray_line).to_have_text(
            f"We got {STRAY_AMOUNT_TEXT} {self.native_symbol}. This link takes USDC only, so it was sent back to the address it came from.",
            timeout=30_000,
        )
        await expect(payer_page.get_by_test_id("invoice_refund_row")).to_contain_text(STRAY_AMOUNT_TEXT)
        await expect(self.pages.find_status_title(payer_page)).to_have_text("Awaiting payment")
        await run.take_screenshot(payer_page, moment="payer_wrong_coin_sent_back")
        await self.database.wait_for_account_events(
            invoice_id, expected_types={"invoice.stray_payment", "invoice.refunded"}
        )
        await self.check_account_sees_wrong_coin_sent_back(run, note=note)

        # Closed by the clock, the stray POL goes to the receiver; recorded while live, so it is not late money.
        await self.database.run_sql(
            f"UPDATE invoices SET expires_at = now() - interval '1 day' WHERE id = '{invoice_id}'"  # noqa: S608
        )
        invoice = await self.api.wait_for_invoice(
            invoice_id,
            description=f"stray {self.native_symbol} swept",
            condition=lambda current: self.invoices.has_final_sweep(current, asset_symbol=self.native_symbol),
        )
        pol_sweeps = [
            sweep
            for sweep in self.documents.read_objects(invoice, "sweeps")
            if sweep["asset_symbol"] == self.native_symbol
        ]
        self.checks.require(
            pol_sweeps[0]["amount"] == STRAY_AMOUNT_TEXT, message=f"{self.native_symbol} sweeps {pol_sweeps}"
        )
        self.checks.require(
            self.documents.read_value(invoice, "stray_payments", 0, "is_swept") is True,
            message=f"stray payments {invoice['stray_payments']}",
        )
        self.checks.require(
            invoice["status"] == "expired" and not invoice["has_late_payment"],
            message=f"after the sweep: {invoice['status']}, has_late_payment {invoice['has_late_payment']}",
        )
        destination_gain = await self.chain.read_native_balance(destination) - destination_balance_before
        self.checks.require(
            destination_gain == stray_wei,
            message=f"the receiver got {destination_gain} wei, the stray {self.native_symbol} was {stray_wei}",
        )
        await self.pages.wait_for_status(payer_page, title="Expired")
        await expect(stray_line).to_contain_text("so it was sent back to the address it came from.")
        await payer_page.context.close()
        account_event_types = await self.database.wait_for_account_events(
            invoice_id,
            expected_types={"invoice.stray_payment", "invoice.refunded", "invoice.expired", "invoice.swept"},
        )
        self.checks.require("invoice.late_payment" not in account_event_types, message=f"events {account_event_types}")
        closed_invoice = await self.replay_unrecorded_wrong_coin(
            destination, transaction_hash_of_no_deposit=str(pol_sweeps[0]["transaction_hash"])
        )
        other_invoice_id, other_refund_reply = await self.check_receiver_settles_on_someone_elses_invoice(run)
        run.check_no_page_errors()
        return {"invoice_id": invoice_id, "stray_transaction": stray_transaction_hash,
                "seconds_until_alert": seconds_until_shown, "stray_refund": stray_refund, "pol_sweeps": pol_sweeps,
                "account_events": account_event_types, "inc_001_replay_invoice_id": closed_invoice["id"],
                "inc_001_replay_refunds": closed_invoice["refunds"], "other_invoice_id": other_invoice_id,
                "other_refund_reply": other_refund_reply, "screenshots": run.screenshot_paths}  # fmt: skip

    async def check_account_sees_wrong_coin_sent_back(self, run: BrowserScenarioRun, *, note: str) -> None:
        """The account, on a phone: the event and the invoice's Drawer say what happened; nothing to press."""
        activity_page = await run.open_phone_page(signed_in=True)
        await activity_page.goto(f"{self.public_base_url}/activity")
        await activity_page.get_by_role("tab", name="Updates").click()
        await expect(activity_page.locator("#event_list")).to_contain_text("Wrong coin received", timeout=30_000)
        await run.take_screenshot(activity_page, moment="account_wrong_coin_event")
        await activity_page.get_by_role("tab", name="Invoices").click()
        await activity_page.locator("#invoice_list button", has_text=note).first.click()
        invoice_overlay = activity_page.get_by_test_id("invoice_actions_overlay")
        await expect(invoice_overlay.get_by_test_id("invoice_stray_payment_block")).to_contain_text(
            f"{STRAY_AMOUNT_TEXT} {self.native_symbol} from {self.wrong_coin_payer.address[:6]}", timeout=30_000
        )
        await self.pages.check_open_sheets_fit_the_screen(activity_page, what="the invoice Drawer on /activity")
        await expect(invoice_overlay.get_by_test_id("stray_refund_handling_line")).to_have_text(
            "Sent back to the wallet it came from."
        )
        await activity_page.wait_for_timeout(600)  # the Drawer's slide settles before the shot
        await run.take_screenshot(activity_page, moment="account_wrong_coin_drawer")
        await activity_page.context.close()

    async def replay_unrecorded_wrong_coin(
        self, destination: str, *, transaction_hash_of_no_deposit: str
    ) -> dict[str, object]:
        """INC-001 as it happened: POL into a deposit the watcher no longer reads is swept as late money, unseen as
        stray; the operator records it from its transaction hash and it goes back by itself, once. Returns the
        invoice."""
        closed_invoice = await self.api.create_invoice(
            amount="25",
            currency="USD",
            asset_symbols=["USDC"],
            destination_address=destination,
            note="Browser e2e: INC-001 replay",
        )
        closed_invoice_id = str(closed_invoice["id"])
        await self.database.run_sql(
            f"UPDATE invoices SET expires_at = now() - interval '1 day' WHERE id = '{closed_invoice_id}'"  # noqa: S608
        )
        await self.api.wait_for_invoice(
            closed_invoice_id, description="expired", condition=lambda current: current["status"] == "expired"
        )
        late_amount_wei = self.chain.to_base_units("30", decimals=18)
        late_payer_balance_before = await self.chain.read_native_balance(self.late_payer.address)
        late_transaction_hash = await self.chain.send_transaction(
            sender=self.late_payer.address, to=str(closed_invoice["deposit_address"]), value_wei=late_amount_wei
        )
        late_receipt = await self.chain.wait_for_receipt(late_transaction_hash)
        late_gas_wei = int(late_receipt["gasUsed"], 16) * int(late_receipt["effectiveGasPrice"], 16)
        closed_invoice = await self.api.wait_for_invoice(
            closed_invoice_id,
            description=f"late {self.native_symbol} swept",
            condition=lambda current: (
                current["has_late_payment"] is True
                and self.invoices.has_final_sweep(current, asset_symbol=self.native_symbol)
            ),
        )
        self.checks.require(
            not closed_invoice["stray_payments"] and not closed_invoice["refunds"],
            message=f"before the CLI: {closed_invoice['stray_payments']} {closed_invoice['refunds']}",
        )
        not_into_deposit_exit_code, not_into_deposit_output = await self.stack.compose.run_operator_cli(
            "record-stray-payment-from-transaction",
            transaction_hash_of_no_deposit,
            "--chain",
            self.network.chain_key,
        )
        self.checks.require(
            not_into_deposit_exit_code == 1 and "moved nothing into a deposit address" in not_into_deposit_output,
            message=f"the sweep transaction recorded as stray: {not_into_deposit_output}",
        )
        cli_exit_code, cli_output = await self.stack.compose.run_operator_cli(
            "record-stray-payment-from-transaction", late_transaction_hash, "--chain", self.network.chain_key
        )
        self.checks.require(
            cli_exit_code == 0 and closed_invoice_id in cli_output,
            message=f"record-stray-payment-from-transaction: {cli_output}",
        )
        closed_invoice = await self.invoices.wait_for_final_stray_refund(
            closed_invoice_id,
            asset_symbol=self.native_symbol,
            description=f"final automatic refund of the recorded stray {self.native_symbol}",
        )
        late_payer_net_wei = await self.chain.read_native_balance(self.late_payer.address) - late_payer_balance_before
        self.checks.require(
            late_payer_net_wei == -late_gas_wei,
            message=f"the INC-001 payer is down {-late_payer_net_wei} wei, gas {late_gas_wei}",
        )
        repeat_exit_code, repeat_output = await self.stack.compose.run_operator_cli(
            "record-stray-payment-from-transaction", late_transaction_hash, "--chain", self.network.chain_key
        )
        self.checks.require(
            repeat_exit_code == 1 and "already recorded" in repeat_output, message=f"recorded twice: {repeat_output}"
        )
        closed_invoice = await self.api.read_invoice(closed_invoice_id)
        self.checks.require(
            len(self.documents.read_list(closed_invoice, "refunds")) == 1
            and closed_invoice["status"] == "expired"
            and closed_invoice["amount_received"] == "0",
            message=f"after the CLI: {closed_invoice}",
        )
        return closed_invoice

    async def check_receiver_settles_on_someone_elses_invoice(
        self, run: BrowserScenarioRun
    ) -> tuple[str, dict[str, object]]:
        """Someone else's address: the float refunds nothing; the seller settles with the payer. Returns the invoice's
        id and the API's refusal of a refund."""
        steps = PayerPageSteps(run)
        other_payer = self.other_sellers_payer
        other_note = "Browser e2e: USDC only, to someone else"
        other_invoice = await self.api.create_invoice(
            amount="25",
            currency="USD",
            asset_symbols=["USDC"],
            destination_address=self.stack.accounts.create().address,
            note=other_note,
        )
        other_invoice_id = str(other_invoice["id"])
        other_stray_wei = self.chain.to_base_units(STRAY_AMOUNT_TEXT, decimals=18)
        await self.chain.wait_for_receipt(
            await self.chain.send_transaction(
                sender=other_payer.address, to=str(other_invoice["deposit_address"]), value_wei=other_stray_wei
            )
        )
        other_invoice = await self.invoices.wait_for_final_stray_payments(
            other_invoice_id, description="final stray payment on someone else's invoice"
        )
        other_handling = self.documents.read_value(other_invoice, "stray_payments", 0, "refund_handling")
        self.checks.require(other_handling == "receiver_settles", message=f"stray handling {other_handling}")
        await asyncio.sleep(5)  # a few watcher ticks: no refund may appear
        error_reply = await self.stack.http_client.post(
            f"{self.api.url}/invoices/{other_invoice_id}/refunds",
            headers=self.api.account_headers,
            json={"to_address": other_payer.address, "amount": STRAY_AMOUNT_TEXT},
        )
        self.checks.require(
            error_reply.status_code == 400 and error_reply.json()["detail"] == "nothing_to_refund",
            message=f"a refund on someone else's invoice answered {error_reply.status_code} {error_reply.text}",
        )
        self.checks.require(
            not (await self.api.read_invoice(other_invoice_id))["refunds"],
            message="a refund was recorded on someone else's invoice",
        )
        other_payer_page = await steps.open_page(InjectedBrowserWallet(self.chain, account=other_payer))
        await other_payer_page.goto(f"{self.public_base_url}/i/{other_invoice_id}")
        await expect(other_payer_page.get_by_test_id("invoice_stray_payment_line")).to_have_text(
            f"We got {STRAY_AMOUNT_TEXT} {self.native_symbol}. This link takes USDC only, so it wasn't counted. It goes to the seller, who "
            "can send it back.",
            timeout=30_000,
        )
        await run.take_screenshot(other_payer_page, moment="payer_wrong_coin_receiver_settles")
        await other_payer_page.context.close()
        settle_page = await run.open_phone_page(signed_in=True)
        await settle_page.goto(f"{self.public_base_url}/activity")
        await settle_page.locator("#invoice_list button", has_text=other_note).first.click()
        other_overlay = settle_page.get_by_test_id("invoice_actions_overlay")
        await expect(other_overlay.get_by_test_id("stray_refund_handling_line")).to_have_text(
            "It went to the receiver with the rest. Settle it with the payer.", timeout=30_000
        )
        await settle_page.wait_for_timeout(600)
        await run.take_screenshot(settle_page, moment="account_wrong_coin_receiver_settles")
        await settle_page.context.close()
        return other_invoice_id, error_reply.json()
