"""Browser scenarios 3, 4 and 6 (e2e/browser_flow.py): what a payer and the account see of a refund, and of money in a
coin the invoice did not ask for."""

import asyncio
import re
import time

from browser_pages import (
    PAGE_STATUS_TIMEOUT_MILLISECONDS,
    AccountFormEntry,
    BrowserScenarioRun,
    FrontPageForm,
    GatewayPages,
    InjectedBrowserWallet,
    ScenarioInvoices,
)
from eth_account.signers.local import LocalAccount
from fork_stack import ForkStack
from json_documents import JSONDocuments
from playwright.async_api import Browser, expect

# What each payer sends of the native coin to an invoice that takes USDC only.
STRAY_AMOUNT_TEXT = "50.25"


class RefundPageScenarios:
    """Money that goes back to the payer: an overpay's excess by itself, an underpaid amount once asked for, a wrong
    coin."""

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
        self.invoices = ScenarioInvoices(stack)
        # Made here, so the stack's warm-up gives each the native coin (ForkStack.warm_fork_state).
        self.wrong_coin_payer = stack.accounts.create()
        self.other_sellers_payer = stack.accounts.create()
        self.late_payer = stack.accounts.create()

    async def scenario_overpaid_refunded_by_itself(self) -> dict[str, object]:
        """The account's $1 invoice on `/` to the operator's own address (only the operator account's own invoices
        paying it get float refunds); the payer picks POL, overpays and the excess comes back by itself. The same
        invoice made signed out is overpaid too and gets nothing back: the receiver settles."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="overpaid_refund")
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
        payer_page = await run.open_phone_page(wallet=wallet)
        await payer_page.goto(link_url)
        await expect(self.pages.find_status_title(payer_page)).to_have_text("Choose how to pay", timeout=30_000)
        await run.check_no_maker_marks(payer_page)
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
        await self.chain.pay_native(str(invoice["deposit_address"]), sender=payer_account.address, value_wei=paid_wei)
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
        await self.chain.pay_native(
            str(pick_reply.json()["deposit_address"]),
            sender=payer_account.address,
            value_wei=40 * self.network.native_unit_wei,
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
        payer_page = await run.open_phone_page(wallet=wallet)
        await payer_page.goto(link_url)
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await run.confirm_coin_and_network(payer_page, asset_symbol=self.native_symbol)
        paid_wei = 20 * self.network.native_unit_wei
        await self.chain.pay_native(str(invoice["deposit_address"]), sender=payer_account.address, value_wei=paid_wei)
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

    async def scenario_wrong_coin_shown_and_sent_back(self) -> dict[str, object]:
        """INC-001: POL sent to a USDC-only invoice paying the operator shows on the payer page within seconds, credits
        nothing, and goes back to the payer by itself in full; after the expiry it is swept to the receiver, not flagged
        late. As it happened: POL into a closed deposit is swept as late money, and
        `record-stray-payment-from-transaction` records it so it goes back, once only. On an invoice to someone else's
        address nothing goes back, the API answers a refund with an error, and both pages say the seller settles it."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="wrong_coin")
        payer_account = self.wrong_coin_payer
        destination = self.stack.operator_destination_address
        destination_balance_before = await self.chain.read_native_balance(destination)
        note = f"Browser e2e: 25 USDC, paid in {self.native_symbol}"
        invoice = await self.api.create_invoice(
            amount="25", currency="USD", asset_symbols=["USDC"], destination_address=destination, note=note
        )
        invoice_id = str(invoice["id"])
        wallet = InjectedBrowserWallet(self.chain, account=payer_account)
        payer_page = await run.open_phone_page(wallet=wallet)
        await payer_page.goto(f"{self.public_base_url}/i/{invoice_id}")
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await run.confirm_coin_and_network(payer_page, asset_symbol="USDC")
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
        stray_refund = self.invoices.list_final_refunds(invoice, asset_symbol=self.native_symbol)[0]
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
        id and the API's error for a refund."""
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
        await self.chain.pay_native(
            str(other_invoice["deposit_address"]), sender=other_payer.address, value_wei=other_stray_wei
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
        other_payer_page = await run.open_phone_page(wallet=InjectedBrowserWallet(self.chain, account=other_payer))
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
