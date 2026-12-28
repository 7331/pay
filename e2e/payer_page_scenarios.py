"""Browser scenarios 1, 2, 7 and 8 (e2e/browser_flow.py): invoices paid from the payer's page, "I've paid" and the lock
on a wallet send."""

from decimal import ROUND_HALF_UP, ROUND_UP, Decimal
import re

from browser_pages import (
    ACCOUNT_DESKTOP_VIEWPORT,
    BROWSER_LOCALE,
    AccountFormEntry,
    BrowserScenarioRun,
    FrontPageForm,
    GatewayPages,
    InjectedBrowserWallet,
    ScenarioInvoices,
)
from fork_stack import ForkStack
from json_documents import JSONDocuments
from playwright.async_api import Browser, expect

# The page asks about a stored send again after Retry-After when the public-write budget (10 a minute per IP) is spent,
# as it is right after the "I paid" scenario.
STORED_SEND_CHECK_TIMEOUT_MILLISECONDS = 90_000


class PageAmounts:
    """What a page shows for an amount the API gave as decimal text."""

    def format_amount(self, decimal_text: str) -> str:
        """formatDecimalForDisplay: the whole part grouped, at most six places (half up), a shorter fraction kept at its
        own width, at least two places."""
        return self.format_rounded(decimal_text, rounding=ROUND_HALF_UP)

    def format_amount_to_send(self, decimal_text: str) -> str:
        """formatAmountToSendForDisplay: like ``format_amount``, but rounded up at six places, so a payer typing the
        shown figure never comes up short."""
        return self.format_rounded(decimal_text, rounding=ROUND_UP)

    def format_rounded(self, decimal_text: str, *, rounding: str) -> str:
        whole_part, _, fraction_part = decimal_text.partition(".")
        if len(fraction_part) > 6:
            rounded = Decimal(decimal_text).quantize(Decimal("0.000001"), rounding=rounding)
            whole_part, _, fraction_part = str(rounded).partition(".")
        return f"{int(whole_part):,}.{fraction_part.ljust(2, '0')}"

    def pad_decimal_places(self, decimal_text: str, *, places: int) -> str:
        """ "23.9831" to 5 places is "23.98310", as the underpaid screen lines up the rest and what arrived."""
        whole_part, _, fraction_part = decimal_text.partition(".")
        return f"{whole_part}.{fraction_part.ljust(places, '0')}"

    def format_fiat(self, amount_text: str, *, currency: str) -> str:
        return {"USD": "$", "EUR": "€"}[currency] + f"{Decimal(amount_text):,.2f}"


class PayerPageScenarios:
    """A payer pays the whole of an invoice, or the rest of it, with the browser wallet's button, or says that it is
    paid."""

    def __init__(self, stack: ForkStack, *, browser: Browser) -> None:
        self.stack = stack
        self.browser = browser
        self.checks = stack.checks
        self.chain = stack.chain
        self.network = stack.chain.network
        self.native_symbol = self.network.native_symbol
        self.api = stack.api
        self.public_base_url = stack.addresses.public_base_url
        self.pages = GatewayPages()
        self.amounts = PageAmounts()
        self.documents = JSONDocuments()
        self.invoices = ScenarioInvoices(stack)
        # Made here, so the stack's warm-up gives each the native coin (ForkStack.warm_fork_state).
        self.usdc_payer = stack.accounts.create()
        self.topping_up_payer = stack.accounts.create()
        # Made here, so the stack's warm-up gives each the native coin (ForkStack.warm_fork_state).
        self.checking_payer = stack.accounts.create()
        self.reloading_payer = stack.accounts.create()
        # POL for gas, no USDC.
        self.failing_payer = stack.accounts.create()

    async def scenario_account_form_usdc_paid_with_browser_wallet(self) -> dict[str, object]:
        """The account's form errors, then a $5 USDC invoice with 15 minutes to pay from Options; the payer sees the
        note, amounts and a QR that decodes to the API's payment URI, and pays with the wallet button: paid and
        swept."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="usdc_wallet")
        payer_account = self.usdc_payer
        await self.chain.fund_with_usdc(payer_account.address, base_units=20 * self.network.usdc_base_units)
        destination = self.stack.accounts.create().address
        note = "Browser e2e: sticker pack, invoice 1"
        link_url = await FrontPageForm(run).create_link_as_account(
            AccountFormEntry(
                currency="USD",
                amount="5",
                assets=["USDC"],
                destination_address=destination,
                note=note,
                lifetime_minutes=15,
            )
        )
        invoice_id = self.pages.read_invoice_id(link_url)
        self.checks.require(
            link_url == f"{self.public_base_url}/i/{invoice_id}", message=f"account page link {link_url}"
        )
        invoice = await self.api.read_public_invoice(invoice_id)
        self.checks.require(
            invoice["price"] == {"amount": "5.00", "currency": "USD"}, message=f"price {invoice['price']}"
        )
        estimated_value = self.documents.read_object(invoice, "estimated_value")
        account_invoice = await self.api.read_invoice(invoice_id)
        lifetime_seconds = self.invoices.measure_lifetime_seconds(account_invoice)
        self.checks.require(
            abs(lifetime_seconds - 15 * 60) < 5,
            message=f"the invoice lives {lifetime_seconds} s, the form asked 15 minutes",
        )
        self.checks.require(
            account_invoice["destination_address"] == destination,
            message=f"destination {account_invoice['destination_address']}",
        )
        wallet = InjectedBrowserWallet(self.chain, account=payer_account)
        payer_page = await run.open_phone_page(wallet=wallet)
        await payer_page.goto(link_url)
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await run.take_screenshot(payer_page, moment="payer_confirm_coin_network")
        await run.confirm_coin_and_network(payer_page, asset_symbol="USDC")
        # Remembered for this tab: a reload goes straight to the address.
        await payer_page.reload()
        await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)
        self.checks.require(
            await payer_page.locator("#pay_with_coin_button").count() == 0, message="a reload asked for the coin again"
        )
        await expect(payer_page.get_by_test_id("invoice_note")).to_have_text(note)
        await expect(payer_page.get_by_test_id("invoice_crypto_amount")).to_have_text(
            self.amounts.format_amount(str(invoice["amount_due"]))
        )
        await expect(payer_page.get_by_test_id("invoice_crypto_symbol")).to_have_text("USDC")
        fiat_line = payer_page.get_by_test_id("invoice_fiat_amount")
        await expect(fiat_line).to_contain_text(self.amounts.format_fiat(str(estimated_value["usd"]), currency="USD"))
        await expect(fiat_line).to_contain_text(self.amounts.format_fiat(str(estimated_value["eur"]), currency="EUR"))
        await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_have_text(str(invoice["deposit_address"]))
        await expect(payer_page.get_by_test_id("invoice_countdown")).to_have_text(re.compile(r"^1[45]:\d\d$"))
        self.checks.require(
            not await self.pages.scrolls_sideways(payer_page), message="the payer page scrolls sideways at 390 px"
        )
        qr_image = payer_page.get_by_test_id("invoice_qr_image")
        await expect(qr_image).to_be_visible()
        await payer_page.wait_for_function(
            "image => image.complete && image.naturalWidth > 0", arg=await qr_image.element_handle()
        )
        await run.take_screenshot(payer_page, moment="payer_invoice_open")
        decoded_payment_uri = await self.pages.decode_qr_code(
            payer_page.get_by_test_id("invoice_qr"),
            screenshot_path=run.screenshot_folder / f"{run.scenario_name}_payer_qr.png",
        )
        self.checks.require(
            decoded_payment_uri == invoice["payment_uri"],
            message=f"the invoice QR reads {decoded_payment_uri!r}, the API's payment_uri is {invoice['payment_uri']!r}",
        )

        # Hold the chain still so the payment sits unfinalized long enough for the page to show "confirming".
        await self.chain.call("evm_setIntervalMining", 0)
        try:
            await payer_page.click("#pay_with_wallet_button")
            await expect(payer_page.get_by_test_id("invoice_wallet_message")).to_contain_text(
                "Sent. This page updates by itself", timeout=30_000
            )
            self.checks.require(
                len(wallet.sent_transaction_hashes) == 1, message=f"wallet sent {wallet.sent_transaction_hashes}"
            )
            # Sent and not yet seen: the button stays locked, so a second tap cannot pay twice.
            pay_button = payer_page.locator("#pay_with_wallet_button")
            await expect(pay_button).to_be_disabled()
            await expect(pay_button).to_have_text("Waiting for confirmation…")
            await self.chain.call("evm_mine")
            await self.chain.wait_for_receipt(wallet.sent_transaction_hashes[0])
            await self.pages.wait_for_status(payer_page, title="Confirming", timeout_milliseconds=30_000)
            # While confirming the API's amount_received is still 0; the page shows the amount seen in payments.
            await expect(payer_page.get_by_test_id("invoice_confirming_amount")).to_contain_text(
                f"{self.amounts.format_amount(str(invoice['amount_due']))} USDC received"
            )
            await run.take_screenshot(payer_page, moment="payer_confirming")
        finally:
            await self.chain.call("evm_setIntervalMining", 1)
        await self.pages.wait_for_status(payer_page, title="Paid")
        await expect(payer_page.get_by_test_id("invoice_received_amount")).to_have_text(
            f"{self.amounts.format_amount(str(invoice['amount_due']))} USDC"
        )
        await run.take_screenshot(payer_page, moment="payer_paid")
        invoice, account_event_types = await self.invoices.wait_for_paid_and_swept(
            invoice_id, expected_event_types={"invoice.payment_detected", "invoice.paid", "invoice.swept"}
        )
        amount_base_units = self.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
        destination_balance = await self.chain.read_usdc_balance(destination)
        self.checks.require(invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid")
        self.checks.require(
            destination_balance == amount_base_units,
            message=f"destination holds {destination_balance}, wanted {amount_base_units}",
        )
        run.check_no_page_errors()
        await payer_page.context.close()
        return {"invoice_id": invoice_id, "amount_due": invoice["amount_due"], "price": invoice["price"],
                "lifetime_seconds": lifetime_seconds, "payment_uri_from_qr": decoded_payment_uri,
                "wallet_methods": sorted(set(wallet.requested_methods)), "payment_tx": wallet.sent_transaction_hashes,
                "destination_usdc_base_units": destination_balance, "account_events": account_event_types,
                "screenshots": run.screenshot_paths}  # fmt: skip

    async def scenario_eur_invoice_underpaid_then_wallet_top_up(self) -> dict[str, object]:
        """A 3 EUR native-coin invoice paid half by a direct send; the page shows the rest, and the wallet button pays
        it."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="eur_underpaid")
        payer_account = self.topping_up_payer
        destination = self.stack.accounts.create().address
        note = "Browser e2e: tip jar"
        link_url = await FrontPageForm(run).create_link_as_account(
            AccountFormEntry(
                currency="EUR", amount="3", assets=[self.native_symbol], destination_address=destination, note=note
            )
        )
        invoice_id = self.pages.read_invoice_id(link_url)
        wallet = InjectedBrowserWallet(self.chain, account=payer_account)
        payer_page = await run.open_phone_page(wallet=wallet)
        await payer_page.goto(link_url)
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await run.confirm_coin_and_network(payer_page, asset_symbol=self.native_symbol)
        await expect(payer_page.get_by_test_id("invoice_note")).to_have_text(note)
        invoice = await self.api.read_public_invoice(invoice_id)
        self.checks.require(
            invoice["price"] == {"amount": "3.00", "currency": "EUR"}, message=f"price {invoice['price']}"
        )
        self.checks.require(
            self.documents.read_value(invoice, "asset", "symbol") == self.native_symbol,
            message=f"asset {invoice['asset']}",
        )
        await expect(payer_page.get_by_test_id("invoice_crypto_amount")).to_have_text(
            self.amounts.format_amount(str(invoice["amount_due"]))
        )
        await run.take_screenshot(payer_page, moment="payer_invoice_open")

        amount_due_wei = self.chain.to_base_units(str(invoice["amount_due"]), decimals=18)
        first_payment_wei = amount_due_wei // 2
        await self.chain.pay_native(
            str(invoice["deposit_address"]), sender=payer_account.address, value_wei=first_payment_wei
        )
        await self.pages.wait_for_status(payer_page, title="Underpaid")
        invoice = await self.api.read_public_invoice(invoice_id)
        remaining_text = str(invoice["amount_remaining"])
        # The hero is the rest to send, padded to as many places as the amount received beside it; the line says so.
        received_text = str(invoice["amount_received"])
        shared_places = max(2, len(remaining_text.partition(".")[2]), len(received_text.partition(".")[2]))
        shown_remaining = self.amounts.format_amount_to_send(
            self.amounts.pad_decimal_places(remaining_text, places=shared_places)
        )
        shown_received = self.amounts.format_amount(
            self.amounts.pad_decimal_places(received_text, places=shared_places)
        )
        await expect(payer_page.get_by_test_id("invoice_crypto_amount")).to_have_text(shown_remaining)
        underpaid_line = payer_page.get_by_test_id("invoice_underpaid_line")
        await expect(underpaid_line).to_have_text(
            f"{shown_received} {self.native_symbol} arrived. Send {shown_remaining} {self.native_symbol} more."
        )
        await run.take_screenshot(payer_page, moment="payer_underpaid")
        await payer_page.click("#pay_with_wallet_button")
        await self.pages.wait_for_status(payer_page, title="Paid")
        self.checks.require(
            len(wallet.sent_transaction_hashes) == 1, message=f"wallet sent {wallet.sent_transaction_hashes}"
        )
        await run.take_screenshot(payer_page, moment="payer_paid")
        invoice, account_event_types = await self.invoices.wait_for_paid_and_swept(
            invoice_id, expected_event_types={"invoice.underpaid", "invoice.paid", "invoice.swept"}
        )
        remaining_wei = self.chain.to_base_units(remaining_text, decimals=18)
        destination_balance = await self.chain.read_native_balance(destination)
        self.checks.require(invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid")
        self.checks.require(
            destination_balance == first_payment_wei + remaining_wei,
            message=f"destination holds {destination_balance} wei, wanted {first_payment_wei + remaining_wei}",
        )
        run.check_no_page_errors()
        await payer_page.context.close()
        return {"invoice_id": invoice_id, "amount_due": invoice["amount_due"], "price": invoice["price"],
                "payments_wei": [first_payment_wei, remaining_wei],
                "wallet_payment_tx": wallet.sent_transaction_hashes, "destination_wei": destination_balance,
                "account_events": account_event_types, "screenshots": run.screenshot_paths}  # fmt: skip

    async def scenario_i_paid_checks_the_chain(self) -> dict[str, object]:
        """ "I've paid": the deposit reread after a right-coin send, then every transaction-hash case on a USDC-only
        invoice, the wrong-coin hash recorded and sent back by itself. The watcher is paused while the page is read, so
        nothing but the check can explain what the page says."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="i_paid")
        messages: dict[str, str] = {}
        payer_account = self.checking_payer
        pol_invoice_id, payment_hash, messages["right_coin_reread"] = await self.find_right_coin_payment(run)

        # A USDC-only invoice to the operator's address: wrong-coin money there goes back by itself.
        usdc_invoice = await self.api.create_invoice(
            amount="25",
            currency="USD",
            asset_symbols=["USDC"],
            destination_address=self.stack.operator_destination_address,
            note="Browser e2e: I paid, USDC only",
        )
        usdc_invoice_id = str(usdc_invoice["id"])
        deposit_address = str(usdc_invoice["deposit_address"])
        wallet = InjectedBrowserWallet(self.chain, account=payer_account)
        payer_page = await run.open_phone_page(wallet=wallet)
        await payer_page.goto(f"{self.public_base_url}/i/{usdc_invoice_id}")
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await run.take_layout_shots(payer_page, moment="payer_confirm_usdc")
        await run.confirm_coin_and_network(payer_page, asset_symbol="USDC")
        await run.take_layout_shots(payer_page, moment="payer_send_screen")
        stray_wei = 30 * self.network.native_unit_wei
        await self.pause_watcher()
        try:
            wrong_coin_hash = await self.chain.send_transaction(
                sender=payer_account.address, to=deposit_address, value_wei=stray_wei
            )
            await self.chain.wait_for_receipt(wrong_coin_hash)
            other_address_hash = await self.chain.send_transaction(
                sender=payer_account.address,
                to=self.stack.accounts.create().address,
                value_wei=self.network.native_unit_wei,
            )
            await self.chain.wait_for_receipt(other_address_hash)
            # Past `finalized` (2 blocks behind on this fork): final, and unseen by the paused watcher.
            await self.chain.call("anvil_mine", hex(4))
            await payer_page.click("#i_paid_button")
            await expect(payer_page.get_by_test_id("payment_check_message")).to_have_text(
                f"Nothing for this invoice on {self.network.display_name} yet.", timeout=30_000
            )
            await expect(payer_page.locator("#transaction_hash_input")).to_be_visible()
            await run.take_screenshot(payer_page, moment="payer_i_paid_asks_for_hash")
            await run.take_layout_shots(payer_page, moment="payer_i_paid_sheet")
            messages["tron_style_hash"] = await run.check_transaction_hash_in_sheet(
                payer_page,
                transaction_hash_text=wrong_coin_hash.removeprefix("0x"),
                expected=re.compile(rf"^That doesn't look like a {re.escape(self.network.display_name)} transaction\."),
            )
            await run.take_screenshot(payer_page, moment="payer_i_paid_not_a_polygon_hash")
            messages["random_hash"] = await run.check_transaction_hash_in_sheet(
                payer_page,
                transaction_hash_text="0x" + "5c" * 32,
                expected=re.compile(
                    rf"^There's no transaction with that hash on {re.escape(self.network.display_name)}\. If you sent on "
                    r"another network, the money doesn't arrive here: contact the seller\.$"
                ),
            )
            await run.take_screenshot(payer_page, moment="payer_i_paid_not_on_chain")
            messages["other_address_hash"] = await run.check_transaction_hash_in_sheet(
                payer_page,
                transaction_hash_text=other_address_hash,
                expected=re.compile(r"^That transaction didn't send money to this invoice's address\."),
            )
            await run.take_screenshot(payer_page, moment="payer_i_paid_other_address")
            messages["wrong_coin_hash"] = await run.check_transaction_hash_in_sheet(
                payer_page,
                transaction_hash_text=wrong_coin_hash,
                expected=re.compile(
                    rf"^We got 30\.00 {self.native_symbol}\. This link takes USDC only, so it's being sent back to the "
                    r"address it came from\.$"
                ),
            )
            await run.take_screenshot(payer_page, moment="payer_i_paid_wrong_coin_recorded")
            recorded = await self.api.read_public_invoice(usdc_invoice_id)
            stray_payments = self.documents.read_objects(recorded, "stray_payments")
            self.checks.require(len(stray_payments) == 1, message=f"stray payments after the hash: {stray_payments}")
            stray_payment = stray_payments[0]
            self.checks.require(
                stray_payment["transaction_hash"] == wrong_coin_hash
                and stray_payment["from_address"] == payer_account.address
                and stray_payment["asset_symbol"] == self.native_symbol
                and stray_payment["is_final"] is True
                and stray_payment["refund_handling"] == "automatic",
                message=f"stray payment {stray_payment}",
            )
            self.checks.require(
                recorded["status"] == "awaiting_payment" and recorded["amount_received"] == "0",
                message=f"the hash check credited the invoice: {recorded['status']} {recorded['amount_received']}",
            )
            # The same hash again records nothing more.
            repeat_reply = await self.stack.http_client.post(
                f"{self.api.url}/public/invoices/{usdc_invoice_id}/payment-checks",
                json={"transaction_hash": wrong_coin_hash},
            )
            self.checks.require(
                repeat_reply.status_code == 200
                and repeat_reply.json()["outcome"] == "wrong_coin_recorded"
                and len(repeat_reply.json()["invoice"]["stray_payments"]) == 1,
                message=f"the repeat check answered {repeat_reply.status_code} {repeat_reply.text[:300]}",
            )
            await payer_page.click("#close_payment_check_button")
            await expect(payer_page.get_by_test_id("payment_check_sheet")).to_have_count(0)
            payer_balance_before_refund = await self.chain.read_native_balance(payer_account.address)
        finally:
            await self.unpause_watcher()

        # Once the watcher runs again, the recorded POL goes back by itself, once.
        refunded_invoice = await self.invoices.wait_for_final_stray_refund(
            usdc_invoice_id,
            asset_symbol=self.native_symbol,
            description=f"final automatic refund of the {self.native_symbol} the hash check recorded",
        )
        pol_refunds = self.invoices.list_refunds(refunded_invoice, asset_symbol=self.native_symbol)
        self.checks.require(
            len(pol_refunds) == 1
            and pol_refunds[0]["amount"] == "30"
            and pol_refunds[0]["to_address"] == payer_account.address,
            message=f"{self.native_symbol} refunds {pol_refunds}",
        )
        refunded_wei = await self.chain.read_native_balance(payer_account.address) - payer_balance_before_refund
        self.checks.require(
            refunded_wei == stray_wei, message=f"the payer got {refunded_wei} wei back, sent {stray_wei}"
        )
        await expect(payer_page.get_by_test_id("invoice_stray_payment_line")).to_have_text(
            f"We got 30.00 {self.native_symbol}. This link takes USDC only, so it was sent back to the address it came from.",
            timeout=60_000,
        )
        await expect(payer_page.get_by_test_id("invoice_refund_row")).to_contain_text("30.00")
        await run.take_screenshot(payer_page, moment="payer_i_paid_wrong_coin_sent_back")
        await payer_page.context.close()
        await self.take_shots_on_desktop_and_in_dark(run, invoice_id=usdc_invoice_id)
        run.check_no_page_errors()
        return {"pol_invoice_id": pol_invoice_id, "usdc_invoice_id": usdc_invoice_id, "payment_tx": payment_hash,
                "wrong_coin_tx": wrong_coin_hash, "other_address_tx": other_address_hash, "messages": messages,
                "pol_refunds": pol_refunds, "screenshots": run.screenshot_paths}  # fmt: skip

    async def find_right_coin_payment(self, run: BrowserScenarioRun) -> tuple[str, str, str]:
        """A right-coin send, then "I've paid": the reread finds it before the watcher does. Returns the invoice's id,
        the payment's hash and what the page said."""
        pol_invoice = await self.api.create_invoice(
            amount="2",
            currency="USD",
            asset_symbols=[self.native_symbol],
            destination_address=self.stack.accounts.create().address,
            note=f"Browser e2e: I paid, {self.native_symbol}",
        )
        pol_invoice_id = str(pol_invoice["id"])
        wallet = InjectedBrowserWallet(self.chain, account=self.checking_payer)
        payer_page = await run.open_phone_page(wallet=wallet)
        await payer_page.goto(f"{self.public_base_url}/i/{pol_invoice_id}")
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await self.pages.expect_pay_with_coin_button_text(
            payer_page, asset_symbol=self.native_symbol, chain_name=self.network.display_name
        )
        await run.take_screenshot(payer_page, moment="payer_confirm_pol")
        await run.confirm_coin_and_network(payer_page, asset_symbol=self.native_symbol)
        await run.take_screenshot(payer_page, moment="payer_send_screen_with_i_paid")
        await self.pause_watcher()
        try:
            payment_hash = await self.chain.send_transaction(
                sender=self.checking_payer.address,
                to=str(pol_invoice["deposit_address"]),
                value_wei=self.chain.to_base_units(str(pol_invoice["amount_due"]), decimals=18),
            )
            await self.chain.wait_for_receipt(payment_hash)
            await payer_page.click("#i_paid_button")
            check_message = payer_page.get_by_test_id("payment_check_message")
            await expect(check_message).to_have_text(
                re.compile(
                    rf"^Found it: [\d,.]+ {self.native_symbol} (is on its way\. It counts as soon as .+|arrived and is counted\.)$"
                ),
                timeout=30_000,
            )
            found_message = await check_message.inner_text()
            await run.take_screenshot(payer_page, moment="payer_i_paid_found")
            # It closes by itself once said.
            await expect(payer_page.get_by_test_id("payment_check_sheet")).to_have_count(0, timeout=10_000)
        finally:
            await self.unpause_watcher()
        await self.pages.wait_for_status(payer_page, title="Paid")
        await payer_page.context.close()
        return pol_invoice_id, payment_hash, found_message

    async def take_shots_on_desktop_and_in_dark(self, run: BrowserScenarioRun, *, invoice_id: str) -> None:
        """Desktop (the sheet is a Dialog there), then the confirm screen in dark."""
        desktop_context = await self.browser.new_context(
            viewport=ACCOUNT_DESKTOP_VIEWPORT,
            locale=BROWSER_LOCALE,
            reduced_motion="reduce",
        )
        desktop_page = run.watch_page(await desktop_context.new_page())
        await desktop_page.goto(f"{self.public_base_url}/i/{invoice_id}")
        await self.pages.wait_for_status(desktop_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await run.take_screenshot(desktop_page, moment="desktop_confirm_usdc")
        await run.confirm_coin_and_network(desktop_page, asset_symbol="USDC")
        await desktop_page.click("#i_paid_button")
        await expect(desktop_page.get_by_role("dialog")).to_be_visible()
        await expect(desktop_page.get_by_test_id("payment_check_message")).to_contain_text(
            f"We got 30.00 {self.native_symbol}", timeout=30_000
        )
        await run.take_screenshot(desktop_page, moment="desktop_i_paid_dialog")
        await desktop_context.close()
        dark_page = await run.open_phone_page(color_scheme="dark")
        await dark_page.goto(f"{self.public_base_url}/i/{invoice_id}")
        await self.pages.wait_for_status(dark_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await run.take_screenshot(dark_page, moment="payer_confirm_usdc_dark")
        await dark_page.context.close()

    async def scenario_send_lock_survives_a_reload(self) -> dict[str, object]:
        """The wallet send's lock is kept per invoice in the tab's sessionStorage: a reload before the invoice moves
        locks the page again and asks the chain about that hash. The watcher is paused for the on-its-way case, so only
        the stored hash can explain the lock."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="send_lock")
        messages: dict[str, str] = {}
        pol_invoice_id, payment_hash, messages["on_its_way"] = await self.check_lock_holds_until_counted(run)
        usdc_invoice_id, reverted_hash, messages["failed"] = await self.check_lock_clears_after_revert(run)
        other_invoice_id, elsewhere_hash, messages["other_address"] = await self.check_lock_clears_after_stray_send(run)
        # The scenarios before spend the 10-a-minute write budget, so a reload's check can get a 429; the page asks
        # again after Retry-After (the lines above prove it got its answer), but Chromium still logs the 429.
        run.page_errors = [error for error in run.page_errors if "status of 429 (Too Many Requests)" not in error]
        run.check_no_page_errors()
        return {"pol_invoice_id": pol_invoice_id, "payment_tx": payment_hash, "usdc_invoice_id": usdc_invoice_id,
                "reverted_tx": reverted_hash, "other_invoice_id": other_invoice_id, "elsewhere_tx": elsewhere_hash,
                "messages": messages, "screenshots": run.screenshot_paths}  # fmt: skip

    async def check_lock_holds_until_counted(self, run: BrowserScenarioRun) -> tuple[str, str, str]:
        """A send on its way stays locked over two reloads and is counted once. Returns the invoice's id, the
        payment's hash and what the page said."""
        # The manual path has no hash to lock on: after a copy and a trip away, "I've paid" is pointed at.
        payer_account = self.reloading_payer
        pol_invoice = await self.invoices.create_within_write_budget(
            amount="2",
            currency="USD",
            asset_symbols=[self.native_symbol],
            destination_address=self.stack.accounts.create().address,
            note="Browser e2e: send lock",
        )
        pol_invoice_id = str(pol_invoice["id"])
        wallet = InjectedBrowserWallet(self.chain, account=payer_account)
        payer_page = await run.open_phone_page(wallet=wallet)
        await payer_page.goto(f"{self.public_base_url}/i/{pol_invoice_id}")
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await run.confirm_coin_and_network(payer_page, asset_symbol=self.native_symbol)
        nudge_line = payer_page.get_by_test_id("payment_check_nudge")
        await run.hide_and_show_page(payer_page)
        self.checks.require(
            await nudge_line.count() == 0, message="the nudge showed without a copy or a wallet hand-off"
        )
        await payer_page.get_by_test_id("invoice_address_copy").click()
        await run.hide_and_show_page(payer_page)
        await expect(nudge_line).to_have_text("Sent it? Tap “I've paid” and we'll look for it.")
        self.checks.require(
            await payer_page.locator("#i_paid_button").count() == 1, message="the nudge added a second I've paid"
        )
        await run.take_screenshot(payer_page, moment="payer_i_paid_nudge")
        await run.take_layout_shots(payer_page, moment="payer_i_paid_nudge")

        pay_button = payer_page.locator("#pay_with_wallet_button")
        wallet_message = payer_page.get_by_test_id("invoice_wallet_message")
        await self.pause_watcher()
        try:
            payment_hash = await run.pay_with_wallet_and_wait_for_lock(payer_page, wallet=wallet)
            await self.chain.wait_for_receipt(payment_hash)
            await payer_page.reload()
            await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)
            await expect(pay_button).to_have_text("Waiting for confirmation…")
            await expect(pay_button).to_be_disabled()
            await expect(wallet_message).to_have_text(
                re.compile(
                    rf"^Your payment is on its way\. This page updates by itself once {re.escape(self.network.display_name)} "
                    r"confirms it\."
                ),
                timeout=STORED_SEND_CHECK_TIMEOUT_MILLISECONDS,
            )
            on_its_way_message = await wallet_message.inner_text()
            await expect(payer_page.get_by_test_id("invoice_qr_lock_overlay")).to_be_visible()
            self.checks.require(
                await nudge_line.count() == 0, message="the nudge shows while the wallet send is locked"
            )
            unseen = await self.api.read_public_invoice(pol_invoice_id)
            self.checks.require(
                unseen["status"] == "awaiting_payment" and not unseen["payments"],
                message=f"the paused watcher counted it already: {unseen['status']} {unseen['payments']}",
            )
            await run.take_screenshot(payer_page, moment="payer_reloaded_still_locked")
            await run.take_layout_shots(payer_page, moment="payer_reloaded_still_locked")
            # A second reload still holds: the page never offers a live "Pay with wallet" while the money is on its way.
            await payer_page.reload()
            await expect(wallet_message).to_contain_text(
                "Your payment is on its way", timeout=STORED_SEND_CHECK_TIMEOUT_MILLISECONDS
            )
            await expect(pay_button).to_be_disabled()
        finally:
            await self.unpause_watcher()
        await self.pages.wait_for_status(payer_page, title="Paid")
        paid_invoice = await self.api.read_public_invoice(pol_invoice_id)
        self.checks.require(
            len(wallet.sent_transaction_hashes) == 1, message=f"the wallet sent {wallet.sent_transaction_hashes}"
        )
        self.checks.require(
            paid_invoice["status"] == "paid" and len(self.documents.read_list(paid_invoice, "payments")) == 1,
            message=f"paid once? {paid_invoice['status']}, payments {paid_invoice['payments']}",
        )
        await payer_page.context.close()
        return pol_invoice_id, payment_hash, on_its_way_message

    async def check_lock_clears_after_revert(self, run: BrowserScenarioRun) -> tuple[str, str, str]:
        """A wallet send that reverted on chain: a reload clears the lock and says no money moved. Returns the
        invoice's id, the transaction's hash and what the page said."""
        usdc_invoice = await self.invoices.create_within_write_budget(
            amount="1",
            currency="USD",
            asset_symbols=["USDC"],
            destination_address=self.stack.accounts.create().address,
            note="Browser e2e: send lock, reverted",
        )
        usdc_invoice_id = str(usdc_invoice["id"])
        wallet = InjectedBrowserWallet(self.chain, account=self.failing_payer, fixed_gas=120_000)
        payer_page = await run.open_phone_page(wallet=wallet)
        await payer_page.goto(f"{self.public_base_url}/i/{usdc_invoice_id}")
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await run.confirm_coin_and_network(payer_page, asset_symbol="USDC")
        reverted_hash = await run.pay_with_wallet_and_wait_for_lock(payer_page, wallet=wallet)
        reverted_status = (await self.chain.wait_for_any_receipt(reverted_hash))["status"]
        self.checks.require(
            reverted_status == "0x0", message=f"the uncovered USDC transfer mined with status {reverted_status}"
        )
        await payer_page.reload()
        wallet_message = payer_page.get_by_test_id("invoice_wallet_message")
        await expect(wallet_message).to_have_text(
            f"Your last payment failed on {self.network.display_name}, so no money moved. You can send it again.",
            timeout=STORED_SEND_CHECK_TIMEOUT_MILLISECONDS,
        )
        failed_message = await wallet_message.inner_text()
        pay_button = payer_page.locator("#pay_with_wallet_button")
        await expect(pay_button).to_have_text("Pay with wallet")
        await expect(pay_button).to_be_enabled()
        self.checks.require(
            await payer_page.get_by_test_id("invoice_qr_lock_overlay").count() == 0,
            message="the QR stays dimmed after a failed send",
        )
        await run.take_screenshot(payer_page, moment="payer_reloaded_failed_send")
        await payer_page.context.close()
        return usdc_invoice_id, reverted_hash, failed_message

    async def check_lock_clears_after_stray_send(self, run: BrowserScenarioRun) -> tuple[str, str, str]:
        """A wallet send that went to another address: a reload clears the lock with one plain line. Returns the
        invoice's id, the transaction's hash and what the page said."""
        other_invoice = await self.invoices.create_within_write_budget(
            amount="1",
            currency="USD",
            asset_symbols=[self.native_symbol],
            destination_address=self.stack.accounts.create().address,
            note="Browser e2e: send lock, elsewhere",
        )
        other_invoice_id = str(other_invoice["id"])
        wallet = InjectedBrowserWallet(
            self.chain, account=self.failing_payer, redirect_native_sends_to=self.stack.accounts.create().address
        )
        payer_page = await run.open_phone_page(wallet=wallet)
        await payer_page.goto(f"{self.public_base_url}/i/{other_invoice_id}")
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await run.confirm_coin_and_network(payer_page, asset_symbol=self.native_symbol)
        elsewhere_hash = await run.pay_with_wallet_and_wait_for_lock(payer_page, wallet=wallet)
        await self.chain.wait_for_receipt(elsewhere_hash)
        await payer_page.reload()
        wallet_message = payer_page.get_by_test_id("invoice_wallet_message")
        await expect(wallet_message).to_have_text(
            "Your last send didn't go to this invoice's address, so it wasn't counted.",
            timeout=STORED_SEND_CHECK_TIMEOUT_MILLISECONDS,
        )
        other_address_message = await wallet_message.inner_text()
        pay_button = payer_page.locator("#pay_with_wallet_button")
        await expect(pay_button).to_have_text("Pay with wallet")
        await expect(pay_button).to_be_enabled()
        await run.take_screenshot(payer_page, moment="payer_reloaded_other_address")
        self.checks.require(
            not await self.pages.scrolls_sideways(payer_page),
            message="the other-address line scrolls sideways at 390 px",
        )
        await payer_page.context.close()
        return other_invoice_id, elsewhere_hash, other_address_message

    async def pause_watcher(self) -> None:
        """Freeze the watcher (`docker compose pause`) so the invoice stays as it is while the chain moves on."""
        await self.stack.compose.run("pause", "watcher")

    async def unpause_watcher(self) -> None:
        await self.stack.compose.run("unpause", "watcher")
