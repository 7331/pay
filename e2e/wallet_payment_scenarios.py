"""Browser scenarios 1 and 2 (e2e/browser_flow.py): invoices made on `/` and paid from the payer's page."""

import re

from browser_scenario_run import BrowserScenarioRun
from flow_command import Scenarios
from fork_stack import ForkStack
from front_page_form import AccountFormEntry, FrontPageForm
from gateway_pages import GatewayPages
from injected_browser_wallet import InjectedBrowserWallet
from json_documents import JSONDocuments
from page_amounts import PageAmounts
from payer_page_steps import PayerPageSteps
from playwright.async_api import Browser, expect
from scenario_invoices import ScenarioInvoices


class WalletPaymentScenarios:
    """A payer pays the whole of an invoice, or the rest of it, with the browser wallet's button."""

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

    def scenarios(self) -> Scenarios:
        return {
            "scenario_account_form_usdc_paid_with_browser_wallet": (
                self.scenario_account_form_usdc_paid_with_browser_wallet
            ),
            "scenario_eur_invoice_underpaid_then_wallet_top_up": self.scenario_eur_invoice_underpaid_then_wallet_top_up,
        }

    async def scenario_account_form_usdc_paid_with_browser_wallet(self) -> dict[str, object]:
        """The account's form errors, then a $5 USDC invoice with 15 minutes to pay from Options; the payer sees the
        note, amounts and a QR that decodes to the API's payment URI, and pays with the wallet button: paid and
        swept."""
        run = BrowserScenarioRun(self.stack, browser=self.browser, scenario_name="usdc_wallet")
        steps = PayerPageSteps(run)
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
        payer_page = await steps.open_page(wallet)
        await payer_page.goto(link_url)
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await run.take_screenshot(payer_page, moment="payer_confirm_coin_network")
        await steps.confirm_coin_and_network(payer_page, asset_symbol="USDC")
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
        steps = PayerPageSteps(run)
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
        payer_page = await steps.open_page(wallet)
        await payer_page.goto(link_url)
        await self.pages.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
        await steps.confirm_coin_and_network(payer_page, asset_symbol=self.native_symbol)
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
        await self.chain.wait_for_receipt(
            await self.chain.send_transaction(
                sender=payer_account.address, to=str(invoice["deposit_address"]), value_wei=first_payment_wei
            )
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
