"""Browser scenarios 3 and 4 (e2e/browser_flow.py): what a payer and the account see of a refund."""

import re

from browser_scenario_run import BrowserScenarioRun
from eth_account.signers.local import LocalAccount
from flow_command import Scenarios
from fork_stack import ForkStack
from front_page_form import AccountFormEntry, FrontPageForm
from gateway_pages import PAGE_STATUS_TIMEOUT_MILLISECONDS, GatewayPages
from injected_browser_wallet import InjectedBrowserWallet
from json_documents import JSONDocuments
from payer_page_steps import PayerPageSteps
from playwright.async_api import Browser, expect


class RefundPageScenarios:
    """Money that goes back to the payer: an overpay's excess by itself, an underpaid amount once asked for."""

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
        # Made here, so the stack's warm-up gives each the native coin (ForkStack.warm_fork_state).
        self.overpaying_payer = stack.accounts.create()
        self.underpaying_payer = stack.accounts.create()

    def scenarios(self) -> Scenarios:
        return {
            "scenario_overpaid_refunded_by_itself": self.scenario_overpaid_refunded_by_itself,
            "scenario_underpaid_refund_requested_on_page_after_the_window": (
                self.scenario_underpaid_refund_requested_on_page_after_the_window
            ),
        }

    async def scenario_overpaid_refunded_by_itself(self) -> dict[str, object]:
        """The account's $1 invoice on `/` to the operator's own address (only the operator account's own invoices
        paying it get float refunds); the payer picks POL, overpays and the excess comes back by itself. The same
        invoice made signed out is overpaid too and gets nothing back: the receiver settles."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="overpaid_refund")
        steps = PayerPageSteps(run)
        payer_account = self.overpaying_payer
        destination = self.stack.operator_destination_address
        signed_out_invoice_id = await self.check_signed_out_operator_destination_invoice_gets_no_float_refund(
            run, payer_account=payer_account
        )
        destination_balance_before = await self.chain.read_native_balance(destination)
        link_url = await FrontPageForm(run).create_link_as_account(
            AccountFormEntry(
                currency="USD",
                amount="1",
                assets=[self.native_symbol, "USDC", "USDT"],
                destination_address=destination,
                note="Browser e2e: one dollar",
            )
        )
        invoice_id = self.pages.read_invoice_id(link_url)
        wallet = InjectedBrowserWallet(self.chain, account=payer_account)
        payer_page = await steps.open_page(wallet)
        await payer_page.goto(link_url)
        await expect(self.pages.find_status_title(payer_page)).to_have_text("Choose how to pay", timeout=30_000)
        await steps.check_no_maker_marks(payer_page)
        offered_assets = [
            self.documents.read_value(option, "asset", "symbol")
            for option in self.documents.read_objects(await self.api.read_public_invoice(invoice_id), "payment_options")
        ]
        self.checks.require(
            offered_assets == [self.native_symbol, "USDC", "USDT"],
            message=f"the invoice offers {offered_assets}, the form ticked {self.native_symbol}, USDC, USDT",
        )
        self.checks.require(
            await payer_page.get_by_test_id(re.compile(r"^coin_option_")).count() == len(offered_assets),
            message="coin rows differ",
        )
        await run.take_screenshot(payer_page, moment="payer_choose_coin")
        # Picking only selects; the forward button commits, back deselects.
        await payer_page.get_by_test_id("coin_option_USDC").click()
        await payer_page.click("#coin_choice_back_button")
        await expect(payer_page.locator("#pay_with_coin_button")).to_have_count(0)
        await payer_page.get_by_test_id("coin_option_POL").click()
        await self.pages.expect_pay_with_coin_button_text(payer_page, asset_symbol=self.native_symbol)
        await run.take_screenshot(payer_page, moment="payer_coin_selected")
        await payer_page.click("#pay_with_coin_button")
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        # That tap confirmed the coin and network: the send screen, no second question.
        await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)
        invoice = await self.api.read_public_invoice(invoice_id)
        amount_due_wei = self.chain.to_base_units(str(invoice["amount_due"]), decimals=18)
        paid_wei = 40 * self.network.native_unit_wei
        await self.chain.wait_for_receipt(
            await self.chain.send_transaction(
                sender=payer_account.address, to=str(invoice["deposit_address"]), value_wei=paid_wei
            )
        )
        payer_balance_before_refund = await self.chain.read_native_balance(payer_account.address)
        await self.pages.wait_for_status(payer_page, title="Paid")
        expected_refund_wei = paid_wei - amount_due_wei
        # One sentence on the extra, ending on where it went and linked to the refund once it is final.
        await expect(payer_page.get_by_test_id("invoice_refund_note")).to_have_text(
            re.compile(rf"^[\d,]+\.\d+ {self.native_symbol} extra went back to {re.escape(payer_account.address[:6])}"),
            timeout=PAGE_STATUS_TIMEOUT_MILLISECONDS,
        )
        await expect(payer_page.get_by_test_id("invoice_refund_note_refund_link")).to_be_visible()
        self.checks.require(
            await payer_page.locator("#refund_request_button").count() == 0,
            message="an automatic refund offered a signing button",
        )
        self.checks.require(
            not wallet.signed_messages, message=f"the wallet was asked to sign {len(wallet.signed_messages)} messages"
        )
        await run.take_screenshot(payer_page, moment="payer_refund_sent")
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final refund", condition=self.api.is_last_refund_final, signed_out=True
        )
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final sweep", condition=self.api.is_last_sweep_final, signed_out=True
        )
        refunded_wei = await self.chain.read_native_balance(payer_account.address) - payer_balance_before_refund
        destination_balance = await self.chain.read_native_balance(destination) - destination_balance_before
        # A USD invoice keeps the dollar amount's exact worth, a hair under the rounded-up amount_due.
        recorded_refund_wei = self.chain.to_base_units(
            str(self.documents.read_value(invoice, "refunds", 0, "amount")), decimals=18
        )
        self.checks.require(
            refunded_wei == recorded_refund_wei,
            message=f"payer got {refunded_wei} wei back, the refund says {recorded_refund_wei}",
        )
        self.checks.require(
            abs(refunded_wei - expected_refund_wei) * 1000 <= amount_due_wei,
            message=f"refund {refunded_wei} wei is off the excess {expected_refund_wei} by over 0.1% of the amount due",
        )
        self.checks.require(
            destination_balance == paid_wei, message=f"destination got {destination_balance} wei, wanted {paid_wei}"
        )
        account_event_types = await self.database.wait_for_account_events(
            invoice_id, expected_types={"invoice.overpaid", "invoice.swept", "invoice.refunded"}
        )
        run.check_no_page_errors()
        await payer_page.context.close()
        return {"invoice_id": invoice_id, "status": invoice["status"], "paid_wei": paid_wei, "refunded_wei": refunded_wei,
                "refunds": invoice["refunds"], "refund_offer_after": invoice["refund_offer"],
                "destination_wei": destination_balance, "account_events": account_event_types,
                "signed_out_invoice_id": signed_out_invoice_id, "screenshots": run.screenshot_paths}  # fmt: skip

    async def check_signed_out_operator_destination_invoice_gets_no_float_refund(
        self, run: BrowserScenarioRun, *, payer_account: LocalAccount
    ) -> str:
        """Signed out on `/`, a $1 invoice to the operator's own address, overpaid: the float refunds only the operator
        account's own invoices, so the receiver settles and nothing goes back. Returns the invoice id."""
        link_url = await FrontPageForm(run).create_link_signed_out(
            receiver_address=self.stack.operator_destination_address, note="Browser e2e: signed out, one dollar"
        )
        invoice_id = self.pages.read_invoice_id(link_url)
        has_no_account = await self.database.run_sql(
            f"SELECT account_id IS NULL FROM invoices WHERE id = '{invoice_id}'"  # noqa: S608
        )
        self.checks.require(
            has_no_account == "t",
            message="a signed-out invoice has an account",
        )
        pick_reply = await self.stack.http_client.post(
            f"{self.api.url}/public/invoices/{invoice_id}/payment-option", json={"asset_symbol": self.native_symbol}
        )
        self.checks.require(
            pick_reply.status_code == 200,
            message=f"pick {self.native_symbol}: {pick_reply.status_code} {pick_reply.text}",
        )
        await self.chain.wait_for_receipt(
            await self.chain.send_transaction(
                sender=payer_account.address,
                to=str(pick_reply.json()["deposit_address"]),
                value_wei=40 * self.network.native_unit_wei,
            )
        )
        invoice = await self.api.wait_for_invoice(
            invoice_id,
            description="overpaid and swept",
            signed_out=True,
            condition=lambda current: current["status"] == "overpaid" and self.api.is_last_sweep_final(current),
        )
        self.checks.require(
            not invoice["refunds"], message=f"a signed-out invoice got a float refund: {invoice['refunds']}"
        )
        refund_offer = self.documents.read_object(invoice, "refund_offer")
        self.checks.require(
            refund_offer["unavailable_reason"] == "receiver_settles", message=f"signed-out refund offer: {refund_offer}"
        )
        return invoice_id

    async def scenario_underpaid_refund_requested_on_page_after_the_window(self) -> dict[str, object]:
        """Underpaid: while the payment window is open the page says what arrived and what is left and offers no refund.
        After it /activity lists the invoice under "Needs you" with a "Resolve" that asks first, and the payer asks for
        the money back from the page with a wallet signature; it lands and the page says so."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="underpaid_refund")
        steps = PayerPageSteps(run)
        payer_account = self.underpaying_payer
        destination = self.stack.operator_destination_address
        destination_balance_before = await self.chain.read_native_balance(destination)
        link_url = await FrontPageForm(run).create_link_as_account(
            AccountFormEntry(
                currency=self.native_symbol,
                amount="40",
                assets=[self.native_symbol],
                destination_address=destination,
                note=f"Browser e2e: forty {self.native_symbol}",
            )
        )
        invoice_id = self.pages.read_invoice_id(link_url)
        invoice = await self.api.read_public_invoice(invoice_id)
        wallet = InjectedBrowserWallet(self.chain, account=payer_account)
        payer_page = await steps.open_page(wallet)
        await payer_page.goto(link_url)
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await steps.confirm_coin_and_network(payer_page, asset_symbol=self.native_symbol)
        paid_wei = 20 * self.network.native_unit_wei
        await self.chain.wait_for_receipt(
            await self.chain.send_transaction(
                sender=payer_account.address, to=str(invoice["deposit_address"]), value_wei=paid_wei
            )
        )
        await self.pages.wait_for_status(payer_page, title="Underpaid")
        # Inside the payment window the underpaid screen asks only for the rest: no refund button and no refund line.
        await expect(payer_page.get_by_test_id("invoice_underpaid_line")).to_contain_text(
            f"{self.native_symbol} arrived.", timeout=30_000
        )
        self.checks.require(
            await payer_page.get_by_test_id("invoice_refund_note").count() == 0,
            message="a refund line shows inside the payment window",
        )
        self.checks.require(
            await payer_page.locator("#refund_request_button").count() == 0,
            message="a refund is offered inside the payment window",
        )
        await run.take_screenshot(payer_page, moment="payer_underpaid_window_open")
        # The fork cannot wait out a real window; the window ends in the database instead.
        await self.database.run_sql(
            f"UPDATE invoices SET expires_at = now() - interval '1 day' WHERE id = '{invoice_id}'"  # noqa: S608
        )
        refund_request_button = payer_page.locator("#refund_request_button")
        await expect(refund_request_button).to_have_text("Get my money back", timeout=30_000)
        await run.take_screenshot(payer_page, moment="payer_refund_offer")
        await self.check_account_refund_offer_asks_first(
            run, invoice_id=invoice_id, payer_address=payer_account.address
        )
        payer_balance_before_refund = await self.chain.read_native_balance(payer_account.address)
        await refund_request_button.click()
        # Once asked, the page says where the money goes and offers nothing to pay with: no "Refresh price", no wallet
        # payment, until the watcher closes it as Refunded (which may already have happened on a fast fork).
        await expect(self.pages.find_status_title(payer_page)).to_have_text(
            re.compile(r"^(Refund on its way|Refunded)$"), timeout=30_000
        )
        if await self.pages.find_status_title(payer_page).inner_text() == "Refund on its way":
            await expect(payer_page.get_by_test_id("invoice_refund_underway_line")).to_contain_text(
                f"Your 20.00 {self.native_symbol} is on its way back to {payer_account.address[:6]}"
            )
        for payment_control in ("#refresh_price_button", "#pay_with_wallet_button", "#refund_request_button"):
            self.checks.require(
                await payer_page.locator(payment_control).count() == 0,
                message=f"{payment_control} still shows after the refund request",
            )
        self.checks.require(
            len(wallet.signed_messages) == 1, message=f"wallet signed {len(wallet.signed_messages)} messages"
        )
        self.checks.require(
            invoice_id in wallet.signed_messages[0], message="the signed refund message does not name the invoice"
        )
        await payer_page.wait_for_timeout(600)  # the screen's fade-in (Motion, not CSS) settles before the shot
        await run.take_screenshot(payer_page, moment="payer_refund_requested")
        await self.pages.wait_for_status(payer_page, title="Refunded")
        await expect(payer_page.get_by_test_id("invoice_closed_line")).to_have_text(
            f"Your 20.00 {self.native_symbol} went back to {payer_account.address[:6]}…{payer_account.address[-4:]}",
            timeout=PAGE_STATUS_TIMEOUT_MILLISECONDS,
        )
        await expect(payer_page.get_by_test_id("invoice_closed_line_refund_link")).to_be_visible()
        await run.take_screenshot(payer_page, moment="payer_refund_sent")
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final refund", condition=self.api.is_last_refund_final
        )
        invoice = await self.api.wait_for_invoice(
            invoice_id, description="final sweep", condition=self.api.is_last_sweep_final
        )
        refunded_wei = await self.chain.read_native_balance(payer_account.address) - payer_balance_before_refund
        destination_balance = await self.chain.read_native_balance(destination) - destination_balance_before
        self.checks.require(refunded_wei == paid_wei, message=f"payer got {refunded_wei} wei back, wanted {paid_wei}")
        self.checks.require(
            destination_balance == paid_wei, message=f"destination got {destination_balance} wei, wanted {paid_wei}"
        )
        run.check_no_page_errors()
        await payer_page.context.close()
        return {"invoice_id": invoice_id, "status": invoice["status"], "refunded_wei": refunded_wei,
                "refunds": invoice["refunds"], "destination_wei": destination_balance,
                "screenshots": run.screenshot_paths}  # fmt: skip

    async def check_account_refund_offer_asks_first(
        self, run: BrowserScenarioRun, *, invoice_id: str, payer_address: str
    ) -> None:
        """On /activity (desktop, so a Dialog) the underpaid invoice past its window is under "Needs you"; its "Resolve"
        opens the invoice's overlay, which offers exactly the API's refund senders, and a tap on one asks in an
        AlertDialog first; "Keep it" refunds nothing (the payer asks for it from the page next)."""
        account_page = await run.open_account_page()
        await account_page.goto(f"{self.public_base_url}/activity")
        needs_you_row = account_page.locator(f'[data-testid="needs_you_row"][data-invoice-id="{invoice_id}"]')
        await expect(needs_you_row).to_contain_text("Underpaid. Accept what arrived or refund it.", timeout=30_000)
        await run.take_screenshot(account_page, moment="account_needs_you")
        await needs_you_row.get_by_test_id("resolve_needs_you_button").click()
        invoice_overlay = account_page.get_by_role("dialog")
        await expect(invoice_overlay).to_be_visible(timeout=30_000)
        refund_sender_buttons = invoice_overlay.get_by_test_id("refund_sender_button")
        await expect(refund_sender_buttons).to_have_count(1)
        await expect(refund_sender_buttons.first).to_contain_text(
            f"Refund 20.00 {self.native_symbol} to {payer_address[:6]}"
        )
        await refund_sender_buttons.first.click()
        refund_confirm = account_page.get_by_role("alertdialog")
        await expect(refund_confirm).to_contain_text(f"Refund 20.00 {self.native_symbol} to")
        await run.take_screenshot(account_page, moment="account_refund_asks_first")
        await refund_confirm.get_by_role("button", name="Keep it").click()
        await expect(refund_confirm).to_have_count(0)
        await account_page.context.close()
