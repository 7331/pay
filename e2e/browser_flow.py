"""Browser end-to-end run on an anvil fork of Polygon mainnet (PLAN.md sections 0, 10 and 12). Run by hand when a page
or the flow behind it changes:

    uv run --project backend python e2e/browser_flow.py [--scratch-folder DIR] [--keep-stack]

The stack comes from e2e/fork_stack.py (the same one e2e/polygon_fork_flow.py drives through the API). Here headless
Chromium (Playwright) uses the pages the way people do: the account on / (with its Options sheet) at desktop width and
a visitor on / at phone width, the payer on /i/... at phone width (390 px) with a minimal EIP-1193 wallet injected as `window.ethereum`. The wallet
holds a fresh local key: it signs `eth_sendTransaction` and `personal_sign` in Python (bridged with `expose_function`) and
forwards everything else to the fork. Scenarios, each checking the page, the API, balances and the recorded events:

The account is the one the stack signed up with a virtual passkey (its session cookie in the account's browser
context); its payout address is the operator's own, the only receiver the float refunds for.

"Create link" lands the maker on the invoice's own page (the address bar is the link) under a share overlay: a Dialog on
the account's desktop, a Drawer on the visitor's phone. Each run reads the link and its QR there and closes it; the maker
then sees the payer view with "This is what your payer sees" and no account tab bar, and a payer opening the link sees
neither.

1. Signed in on /, the New tab is current; the account submits an empty amount (the error shows under the amount,
   not by the button, and goes once it is typed), then makes a $5 USDC invoice with 15 minutes to pay in Options; the payer sees note, amounts, QR (decoded, the API's EIP-681 URI) and
   address, pays with the wallet button; the page goes confirming, then paid; USDC swept; paid and swept events.
2. The account makes a 3 EUR POL invoice on / (EUR in Options); the payer pays half by a direct send, sees underpaid with the rest,
   pays the rest with the wallet button; paid and swept.
3. Signed out on / at phone width, a visitor is refused without a receiver and below $1, then makes a $1 invoice to the
   operator's address in the default coins (POL, USDC, USDT, not every listed coin), with no account tab bar and a
   note behind "Add a note"; the share Drawer names the
   receiver and those coins; a tap on a coin through the open share Drawer selects nothing, after "Done" the coin
   commit stays disabled for the maker, a reload keeps the share icon and not the overlay, Back gives a fresh form,
   "Make another" a form that keeps the receiver; the payer selects USDC, goes back, selects
   POL and commits with the forward button ("Pay <amount> POL on Polygon", which also confirms the coin and network, so
   the send screen follows at once), then overpays 40 POL by a direct send; the excess goes back by itself once final,
   with nothing to sign, and the paid screen says in one sentence where it went, linked to the refund.
4. A POL invoice to the operator's address underpaid; while the payment window is open the page says what arrived
   and what is left and offers no refund (no button, no line); after it the account's /activity lists it under "Needs
   you", whose "Resolve" opens the overlay that offers that one sender and asks before refunding; the payer asks for
   the money back from the page, the wallet signs, the page says where it goes with nothing left to pay with, it lands
   back and the page shows it refunded, in one sentence naming the amount and the address.
5. Quantity link: the account sets "How many payers" to 2 in /'s Options and lands on /l/... under the share overlay; payer A picks
   USDC and pays from the wallet, payer B picks POL and pays; a third payer sees "Sold out" (light and dark) and the
   API refuses 409 `sold_out`; /activity's Links tab says "Sold 2 of 2" with both payers. Race: two slot requests at
   once for a quantity-1 link get exactly one invoice; the page says "All taken for now"; closed from /activity, the
   page says "Link closed".
6. Wrong coin (INC-001): a USDC-only invoice to the operator's address gets POL instead; within seconds the payer page
   says so in an Alert and the invoice stays awaiting payment with nothing received; once final the POL goes back to
   the payer by itself, in full, and /activity shows "Wrong coin received" with no button; once expired the rescan
   sweeps it, not late, and the sweep shows its coin. INC-001 replayed: POL into a closed deposit is swept as late,
   then `record-stray-payment-from-transaction` records it and it goes back by itself, once. On an invoice to someone
   else's address nothing goes back and both pages say the seller settles it.
7. "I've paid", with the watcher paused so the page cannot move on by itself: after a direct POL
   send, the check rereads the deposit, says the payment is on its way (or counted) and closes; then on a USDC-only
   invoice nothing shows yet, so it asks for the hash: a Tron-style id doesn't look like a Polygon hash, a random 0x
   hash isn't on the chain, a send to another address says so, and the hash of 30 POL sent to this deposit records it
   as wrong-coin money, which goes back by itself once the watcher runs again. The one-coin confirm (the coin row
   picked, "Pay 25.00 USDC on Polygon") and the sheet are shot at 360, 390 and 430 px and on a desktop, the confirm
   dark too.
8. The send lock survives a reload (2026-10-12): a copy, the page hidden and shown again, and a muted line points at
   "I've paid"; then, with the watcher paused, the wallet pays and the page is reloaded: still "Waiting for
   confirmation…", no live "Pay with wallet", the QR dimmed and "Your payment is on its way"; the watcher resumes and
   it counts once. A reload after a wallet send that reverted on chain, or one the wallet sent to another address,
   clears the lock and says so.

9. Watcher silence: with the watcher stopped, the API records one "Needs the operator" alert (`watcher_not_ticking`)
   on the operator's account about two minutes later, then the watcher starts again.

10. Settings on a 375 px phone (in Chromium: WebKit sends no Secure cookie to http://localhost): the groups read Getting
   paid, Payer page, Security, Connect, Records, and every row's sheet lies within the screen (no element past an edge,
   no sideways scroll, the export sheet with both dates filled); the Coins and networks sheet refuses a 3-minute window
   under its field, says the network counts a payment at its finalized block (no count to set), and saves 45 minutes
   and 2.5% (typed "2,5");
   an invoice made on / with Options left empty, an API invoice and a quantity link's payer invoice without terms take
   them, an API invoice naming 10 minutes and 0.5% keeps its own; an unknown network is refused; the defaults are
   cleared at the end. Every sheet the other scenarios open (options and coins on /, the share overlay, "I've paid",
   the link and invoice Drawers on /activity) is checked the same way at its page's width.

Screenshots of each key moment, the log and the results go to the scratch folder. Nothing is sent to a real network.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, ROUND_UP, Decimal
from functools import partial
import re
import sys
import time

from account_passkey_session import ACCOUNT_SESSION_COOKIE_NAME
from browser_scenario_run import ACCOUNT_DESKTOP_VIEWPORT, BROWSER_LOCALE, PAYER_PHONE_VIEWPORT, BrowserScenarioRun
from eth_account import Account
from eth_account.signers.local import LocalAccount
from flow_checks import FlowChecks
from flow_command import FlowCommand, Scenarios
from fork_chain_client import ForkChainClient
from fork_chains import ForkChains
from fork_stack import ForkStack
from fork_stack_settings import ForkStackSettings
from gateway_pages import PAGE_STATUS_TIMEOUT_MILLISECONDS, GatewayPages
import httpx
from injected_browser_wallet import InjectedBrowserWallet
from playwright.async_api import Browser, Page, async_playwright, expect
from stack_addresses import StackAddresses
import uvloop

SETTINGS = ForkStackSettings()
CHAINS = ForkChains(SETTINGS)
NETWORK = CHAINS.primary
ADDRESSES = StackAddresses(SETTINGS)
CHECKS = FlowChecks()
PAGES = GatewayPages()
API_URL = ADDRESSES.api_url
PUBLIC_BASE_URL = ADDRESSES.public_base_url
FORK_CHAIN_KEY = NETWORK.chain_key
FORK_CHAIN_NAME = NETWORK.display_name
NATIVE_SYMBOL = NETWORK.native_symbol
NATIVE_UNIT_WEI = NETWORK.native_unit_wei
USDC_BASE_UNITS = NETWORK.usdc_base_units

# Made at import, so the stack's warm-up gives each POL (ForkStack.warm_fork_state).
PAYER_ACCOUNTS = [Account.create() for _ in range(12)]
PUBLIC_BASE_HOST = "localhost"
# The page asks about a stored send again after Retry-After when the public-write budget (10 a minute per IP) is spent,
# as it is right after the "I paid" scenario.
STORED_SEND_CHECK_TIMEOUT_MILLISECONDS = 90_000


# ---- Reading what the pages show ----


def format_amount_like_the_page(decimal_text: str) -> str:
    """amount_formatting.ts formatDecimalForDisplay: the whole part grouped, at most six places (half up), a shorter
    fraction kept at its own width, at least two places."""
    whole_part, _, fraction_part = decimal_text.partition(".")
    if len(fraction_part) > 6:
        rounded = Decimal(decimal_text).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
        whole_part, _, fraction_part = str(rounded).partition(".")
    return f"{int(whole_part):,}.{fraction_part.ljust(2, '0')}"


def format_amount_to_send_like_the_page(decimal_text: str) -> str:
    """amount_formatting.ts formatAmountToSendForDisplay: like format_amount_like_the_page, but rounded up at six
    places, so a payer typing the shown figure never comes up short."""
    whole_part, _, fraction_part = decimal_text.partition(".")
    if len(fraction_part) > 6:
        rounded = Decimal(decimal_text).quantize(Decimal("0.000001"), rounding=ROUND_UP)
        whole_part, _, fraction_part = str(rounded).partition(".")
    return f"{int(whole_part):,}.{fraction_part.ljust(2, '0')}"


def pad_decimal_places(decimal_text: str, places: int) -> str:
    """ "23.9831" to 5 places is "23.98310", as the underpaid screen lines up the rest and what arrived."""
    whole_part, _, fraction_part = decimal_text.partition(".")
    return f"{whole_part}.{fraction_part.ljust(places, '0')}"


def format_fiat_like_the_page(amount_text: str, *, currency: str) -> str:
    return {"USD": "$", "EUR": "€"}[currency] + f"{Decimal(amount_text):,.2f}"


async def confirm_coin_and_network(payer_page: Page, *, asset_symbol: str) -> None:
    """The one tap before the address shows on an invoice whose coin is already fixed (one coin
    only): the coin row shows picked, no address or QR until the payer taps "Pay 5.00 USDC on Polygon"; then the send
    screen. A coin picked on the page commits and confirms with the same tap, so it needs no second one."""
    confirm_button = payer_page.locator("#pay_with_coin_button")
    await PAGES.expect_pay_with_coin_button_text(payer_page, asset_symbol=asset_symbol)
    CHECKS.require(
        await payer_page.locator("#coin_choice_back_button").count() == 0, message="a fixed coin offers Back"
    )
    CHECKS.require(
        await payer_page.get_by_test_id("invoice_deposit_address").count() == 0
        and await payer_page.get_by_test_id("invoice_qr").count() == 0,
        message="the address or QR shows before the coin and network are confirmed",
    )
    await confirm_button.click()
    await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)


# ---- The account form and the front page ----


@dataclass
class AccountFormEntry:
    currency: str
    assets: list[str]
    destination_address: str
    note: str
    amount: str
    lifetime_minutes: int | None = None
    # Above 1, / makes a quantity link (/l/...) instead of an invoice.
    quantity: int | None = None


async def check_payer_sees_no_maker_marks(payer_page: Page) -> None:
    CHECKS.require(
        await payer_page.get_by_test_id("creator_share_overlay").count() == 0, message="a payer sees the share overlay"
    )
    CHECKS.require(
        await payer_page.locator("#payer_preview_bar").count() == 0, message="a payer sees the maker's preview bar"
    )
    CHECKS.require(
        await payer_page.locator("#reopen_share_overlay_button").count() == 0,
        message="a payer sees the maker's share icon",
    )


async def create_link_on_account_page(run: BrowserScenarioRun, entry: AccountFormEntry) -> str:
    """Fill / the way an account does, submit, land on the invoice under the share overlay, check its link and QR,
    close it; the account's own invoice opened afresh still says it is the payer's view. Returns the link."""
    account_page = await run.open_account_page()
    await fill_account_form(run, account_page=account_page, entry=entry)
    await account_page.click("#create_button")
    link_url = await run.read_link_from_share_overlay(account_page, who="account")
    await PAGES.close_share_overlay_and_check_payer_preview(account_page)
    # The account's tab bar belongs to its own pages, never to a payer page, even signed in.
    CHECKS.require(
        await account_page.locator("#account_tab_new").count() == 0,
        message="the account tab bar shows on the payer page",
    )
    # Without this tab's history entry, the signed-in owner is still told it is the payer's view, with no share icon.
    owner_page = run.watch_page(await account_page.context.new_page())
    await owner_page.goto(link_url)
    await expect(owner_page.locator("#payer_preview_bar")).to_be_visible(timeout=30_000)
    CHECKS.require(
        await owner_page.locator("#reopen_share_overlay_button").count() == 0,
        message="a fresh tab got the creating tab's share icon",
    )
    await account_page.context.close()
    return link_url


async def fill_account_form(run: BrowserScenarioRun, *, account_page: Page, entry: AccountFormEntry) -> None:
    """/ filled as the entry says, signed in, up to the create button: the options in their sheet, the coins in theirs,
    the receiver behind "Change" and the note behind "Add a note"."""
    await account_page.goto(f"{PUBLIC_BASE_URL}/")
    await expect(account_page.locator("#account_sheet_trigger")).to_have_text(re.compile(r"^@"))
    await expect(account_page.locator("#create_button")).to_be_enabled()
    await expect(account_page.locator("#account_tab_new")).to_have_attribute("aria-current", "page")
    # A refused submit marks the field under itself, and typing clears it.
    await account_page.fill("#amount_input", "")
    await account_page.click("#create_button")
    await expect(account_page.locator("#amount_error")).to_contain_text("amount")
    CHECKS.require(
        await account_page.locator("#form_message_area").count() == 0, message="/ put a field's error by the button"
    )
    await run.take_screenshot(account_page, moment="account_form_field_error")
    await account_page.click("#invoice_options_button")
    await expect(account_page.locator("#quantity_input")).to_be_visible()
    await PAGES.check_open_sheets_fit_the_screen(account_page, what="the options sheet")
    # The stack enables only local_fork, so the options show no chain picker.
    CHECKS.require(
        await account_page.locator("#chain_select").count() == 0,
        message="the options show a chain picker with one chain enabled",
    )
    await account_page.click("#currency_select")
    await account_page.get_by_role("option", name=entry.currency, exact=True).click()
    if entry.quantity is not None:
        await account_page.fill("#quantity_input", str(entry.quantity))
    if entry.lifetime_minutes is not None:
        await account_page.fill("#lifetime_minutes_input", str(entry.lifetime_minutes))
    await run.take_screenshot(account_page, moment="account_form_options")
    await account_page.click("#invoice_options_done_button")
    await expect(account_page.locator("#invoice_options_sheet")).to_have_count(0)
    await account_page.fill("#amount_input", entry.amount)
    await expect(account_page.locator("#amount_error")).to_have_count(0)
    await account_page.click("#accepted_coins_button")
    coin_toggles = account_page.locator('[data-testid^="accepted_coin_toggle_"]')
    await expect(coin_toggles.first).to_be_visible()
    await PAGES.check_open_sheets_fit_the_screen(account_page, what="the coins sheet on /")
    # Tick the wanted coins first, then untick the rest: the picker keeps at least one ticked.
    for wanted in (True, False):
        for coin_toggle in await coin_toggles.all():
            symbol = str(await coin_toggle.get_attribute("data-testid")).removeprefix("accepted_coin_toggle_")
            is_pressed = await coin_toggle.get_attribute("aria-pressed") == "true"
            if await coin_toggle.is_enabled() and (symbol in entry.assets) == wanted and is_pressed != wanted:
                await coin_toggle.click()
    ticked_assets = [
        str(await coin_toggle.get_attribute("data-testid")).removeprefix("accepted_coin_toggle_")
        for coin_toggle in await coin_toggles.all()
        if await coin_toggle.get_attribute("aria-pressed") == "true"
    ]
    CHECKS.require(
        sorted(ticked_assets) == sorted(entry.assets),
        message=f"account form coins {ticked_assets}, wanted {entry.assets}",
    )
    await account_page.click("#accepted_coins_done_button")
    await expect(account_page.locator("#accepted_coins_summary")).to_have_text(", ".join(ticked_assets))
    # Signed in the receiver starts as the payout address, shown short; "Change" gives the whole field.
    await account_page.click("#change_receiver_address_button")
    await account_page.fill("#receiver_address_input", entry.destination_address)
    await account_page.click("#add_note_button")
    await account_page.fill("#note_input", entry.note)
    await account_page.wait_for_timeout(
        500
    )  # the note opens with a Motion spring, which `animations="disabled"` doesn't skip
    await run.take_screenshot(account_page, moment="account_form_filled")


async def check_paid_and_swept(
    context: ForkStack, invoice_id: str, *, expected_event_types: set[str]
) -> tuple[dict[str, object], list[str]]:
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final sweep", condition=context.api.is_last_sweep_final
    )
    account_event_types = await context.database.wait_for_account_events(
        invoice_id, expected_types=expected_event_types
    )
    return invoice, account_event_types


# ---- Scenarios ----


async def scenario_account_form_usdc_paid_with_browser_wallet(
    context: ForkStack, *, browser: Browser
) -> dict[str, object]:
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="usdc_wallet")
    payer_account = PAYER_ACCOUNTS[0]
    await context.chain.fund_with_usdc(payer_account.address, base_units=20 * USDC_BASE_UNITS)
    destination = context.accounts.create().address
    note = "Browser e2e: sticker pack, invoice 1"
    link_url = await create_link_on_account_page(
        run,
        AccountFormEntry(currency="USD", amount="5", assets=["USDC"], destination_address=destination, note=note,
                       lifetime_minutes=15),
    )  # fmt: skip
    invoice_id = PAGES.read_invoice_id(link_url)
    CHECKS.require(link_url == f"{PUBLIC_BASE_URL}/i/{invoice_id}", message=f"account page link {link_url}")
    invoice = await context.api.read_public_invoice(invoice_id)
    CHECKS.require(invoice["price"] == {"amount": "5.00", "currency": "USD"}, message=f"price {invoice['price']}")
    estimated_value = dict(invoice["estimated_value"])  # ty: ignore[no-matching-overload]
    account_invoice = await context.api.read_invoice(invoice_id)
    lifetime_seconds = (datetime.fromisoformat(str(account_invoice["expires_at"]))
                        - datetime.fromisoformat(str(account_invoice["created_at"]))).total_seconds()  # fmt: skip
    CHECKS.require(
        abs(lifetime_seconds - 15 * 60) < 5,
        message=f"the invoice lives {lifetime_seconds} s, the form asked 15 minutes",
    )
    CHECKS.require(
        account_invoice["destination_address"] == destination,
        message=f"destination {account_invoice['destination_address']}",
    )
    wallet = InjectedBrowserWallet(chain=context.chain, account=payer_account)
    payer_page = run.watch_page(await (await run.open_payer_context(wallet)).new_page())
    await payer_page.goto(link_url)
    await PAGES.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
    await run.take_screenshot(payer_page, moment="payer_confirm_coin_network")
    await confirm_coin_and_network(payer_page, asset_symbol="USDC")
    # Remembered for this tab: a reload goes straight to the address.
    await payer_page.reload()
    await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)
    CHECKS.require(
        await payer_page.locator("#pay_with_coin_button").count() == 0, message="a reload asked for the coin again"
    )
    await expect(payer_page.get_by_test_id("invoice_note")).to_have_text(note)
    await expect(payer_page.get_by_test_id("invoice_crypto_amount")).to_have_text(
        format_amount_like_the_page(str(invoice["amount_due"]))
    )
    await expect(payer_page.get_by_test_id("invoice_crypto_symbol")).to_have_text("USDC")
    fiat_line = payer_page.get_by_test_id("invoice_fiat_amount")
    await expect(fiat_line).to_contain_text(format_fiat_like_the_page(str(estimated_value["usd"]), currency="USD"))
    await expect(fiat_line).to_contain_text(format_fiat_like_the_page(str(estimated_value["eur"]), currency="EUR"))
    await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_have_text(str(invoice["deposit_address"]))
    await expect(payer_page.get_by_test_id("invoice_countdown")).to_have_text(re.compile(r"^1[45]:\d\d$"))
    CHECKS.require(not await PAGES.scrolls_sideways(payer_page), message="the payer page scrolls sideways at 390 px")
    qr_image = payer_page.get_by_test_id("invoice_qr_image")
    await expect(qr_image).to_be_visible()
    await payer_page.wait_for_function(
        "image => image.complete && image.naturalWidth > 0", arg=await qr_image.element_handle()
    )
    await run.take_screenshot(payer_page, moment="payer_invoice_open")
    decoded_payment_uri = await PAGES.decode_qr_code(
        payer_page.get_by_test_id("invoice_qr"),
        screenshot_path=context.scratch_folder / "screenshots" / f"{run.scenario_name}_payer_qr.png",
    )
    CHECKS.require(decoded_payment_uri == invoice["payment_uri"],
          message=f"the invoice QR reads {decoded_payment_uri!r}, the API's payment_uri is {invoice['payment_uri']!r}")  # fmt: skip

    # Hold the chain still so the payment sits unfinalized long enough for the page to show "confirming".
    await context.chain.call("evm_setIntervalMining", 0)
    try:
        await payer_page.click("#pay_with_wallet_button")
        await expect(payer_page.get_by_test_id("invoice_wallet_message")).to_contain_text(
            "Sent. This page updates by itself", timeout=30_000
        )
        CHECKS.require(
            len(wallet.sent_transaction_hashes) == 1, message=f"wallet sent {wallet.sent_transaction_hashes}"
        )
        # Sent and not yet seen: the button stays locked, so a second tap cannot pay twice.
        pay_button = payer_page.locator("#pay_with_wallet_button")
        await expect(pay_button).to_be_disabled()
        await expect(pay_button).to_have_text("Waiting for confirmation…")
        await context.chain.call("evm_mine")
        await context.chain.wait_for_receipt(wallet.sent_transaction_hashes[0])
        await PAGES.wait_for_status(payer_page, title="Confirming", timeout_milliseconds=30_000)
        # While confirming the API's amount_received is still 0; the page shows the amount seen in payments.
        await expect(payer_page.get_by_test_id("invoice_confirming_amount")).to_contain_text(
            f"{format_amount_like_the_page(str(invoice['amount_due']))} USDC received"
        )
        await run.take_screenshot(payer_page, moment="payer_confirming")
    finally:
        await context.chain.call("evm_setIntervalMining", 1)
    await PAGES.wait_for_status(payer_page, title="Paid")
    await expect(payer_page.get_by_test_id("invoice_received_amount")).to_have_text(
        f"{format_amount_like_the_page(str(invoice['amount_due']))} USDC"
    )
    await run.take_screenshot(payer_page, moment="payer_paid")
    invoice, account_event_types = await check_paid_and_swept(
        context, invoice_id, expected_event_types={"invoice.payment_detected", "invoice.paid", "invoice.swept"}
    )
    amount_base_units = context.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
    destination_balance = await context.chain.read_usdc_balance(destination)
    CHECKS.require(invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid")
    CHECKS.require(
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


async def scenario_eur_invoice_underpaid_then_wallet_top_up(
    context: ForkStack, *, browser: Browser
) -> dict[str, object]:
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="eur_underpaid")
    payer_account = PAYER_ACCOUNTS[1]
    destination = context.accounts.create().address
    note = "Browser e2e: tip jar"
    link_url = await create_link_on_account_page(
        run,
        AccountFormEntry(currency="EUR", amount="3", assets=[NATIVE_SYMBOL], destination_address=destination, note=note),
    )  # fmt: skip
    invoice_id = PAGES.read_invoice_id(link_url)
    wallet = InjectedBrowserWallet(chain=context.chain, account=payer_account)
    payer_page = run.watch_page(await (await run.open_payer_context(wallet)).new_page())
    await payer_page.goto(link_url)
    await PAGES.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
    await confirm_coin_and_network(payer_page, asset_symbol=NATIVE_SYMBOL)
    await expect(payer_page.get_by_test_id("invoice_note")).to_have_text(note)
    invoice = await context.api.read_public_invoice(invoice_id)
    CHECKS.require(invoice["price"] == {"amount": "3.00", "currency": "EUR"}, message=f"price {invoice['price']}")
    CHECKS.require(dict(invoice["asset"])["symbol"] == NATIVE_SYMBOL, message=f"asset {invoice['asset']}")  # ty: ignore[no-matching-overload]
    await expect(payer_page.get_by_test_id("invoice_crypto_amount")).to_have_text(
        format_amount_like_the_page(str(invoice["amount_due"]))
    )
    await run.take_screenshot(payer_page, moment="payer_invoice_open")

    amount_due_wei = context.chain.to_base_units(str(invoice["amount_due"]), decimals=18)
    first_payment_wei = amount_due_wei // 2
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=payer_account.address, to=str(invoice["deposit_address"]),
                         value_wei=first_payment_wei),
    )  # fmt: skip
    await PAGES.wait_for_status(payer_page, title="Underpaid")
    invoice = await context.api.read_public_invoice(invoice_id)
    remaining_text = str(invoice["amount_remaining"])
    # The hero is the rest to send, padded to as many places as the amount received beside it; the line says so.
    received_text = str(invoice["amount_received"])
    shared_places = max(2, len(remaining_text.partition(".")[2]), len(received_text.partition(".")[2]))
    await expect(payer_page.get_by_test_id("invoice_crypto_amount")).to_have_text(
        format_amount_to_send_like_the_page(pad_decimal_places(remaining_text, shared_places))
    )
    underpaid_line = payer_page.get_by_test_id("invoice_underpaid_line")
    await expect(underpaid_line).to_have_text(
        f"{format_amount_like_the_page(pad_decimal_places(received_text, shared_places))} {NATIVE_SYMBOL} arrived. "
        f"Send {format_amount_to_send_like_the_page(pad_decimal_places(remaining_text, shared_places))} {NATIVE_SYMBOL} more."
    )
    await run.take_screenshot(payer_page, moment="payer_underpaid")
    await payer_page.click("#pay_with_wallet_button")
    await PAGES.wait_for_status(payer_page, title="Paid")
    CHECKS.require(len(wallet.sent_transaction_hashes) == 1, message=f"wallet sent {wallet.sent_transaction_hashes}")
    await run.take_screenshot(payer_page, moment="payer_paid")
    invoice, account_event_types = await check_paid_and_swept(
        context, invoice_id, expected_event_types={"invoice.underpaid", "invoice.paid", "invoice.swept"}
    )
    remaining_wei = context.chain.to_base_units(remaining_text, decimals=18)
    destination_balance = await context.chain.read_native_balance(destination)
    CHECKS.require(invoice["status"] == "paid", message=f"status {invoice['status']}, expected paid")
    CHECKS.require(destination_balance == first_payment_wei + remaining_wei,
          message=f"destination holds {destination_balance} wei, wanted {first_payment_wei + remaining_wei}")  # fmt: skip
    run.check_no_page_errors()
    await payer_page.context.close()
    return {"invoice_id": invoice_id, "amount_due": invoice["amount_due"], "price": invoice["price"], "payments_wei": [first_payment_wei, remaining_wei],
            "wallet_payment_tx": wallet.sent_transaction_hashes, "destination_wei": destination_balance,
            "account_events": account_event_types, "screenshots": run.screenshot_paths}  # fmt: skip


async def create_link_signed_out_on_front_page(run: BrowserScenarioRun, *, receiver_address: str, note: str) -> str:
    """A visitor with no account on `/` (no account tab bar): an amount below $1 and a missing receiver are refused
    under their own fields, then the receiver, a note behind "Add a note", the $1 chip and "Create link" make a one-off
    invoice and land on its page under the
    share Drawer. A tap on a coin through the Drawer selects nothing; after "Done" the commit stays disabled for the
    maker; a reload keeps the share icon, not the Drawer; Back gives a fresh form. Returns the invoice page's URL."""
    visitor_context = await run.browser.new_context(
        viewport=PAYER_PHONE_VIEWPORT,
        locale=BROWSER_LOCALE,
        device_scale_factor=3,
        is_mobile=True,
        has_touch=True,
    )
    visitor_page = run.watch_page(await visitor_context.new_page())
    await visitor_page.goto(f"{PUBLIC_BASE_URL}/")
    await expect(visitor_page.locator("#account_sheet_trigger")).to_have_text("Sign in")
    await expect(visitor_page.locator("#create_button")).to_be_enabled()
    CHECKS.require(
        await visitor_page.locator("#account_tab_new").count() == 0,
        message="a signed-out visitor sees the account tab bar",
    )
    # The default coins are ticked: POL, USDC and USDT, whatever else the chain lists.
    await expect(visitor_page.locator("#accepted_coins_summary")).to_have_text(f"{NATIVE_SYMBOL}, USDC, USDT")
    await visitor_page.get_by_test_id("quick_amount_1").click()
    await visitor_page.click("#create_button")
    await expect(visitor_page.locator("#receiver_address_error")).to_contain_text("wallet address")
    CHECKS.require(
        await visitor_page.locator("#add_note_button").count() == 0,
        message="the note is offered before the address is valid",
    )
    await visitor_page.fill("#receiver_address_input", receiver_address)
    await visitor_page.click("#add_note_button")
    await visitor_page.fill("#note_input", note)
    await visitor_page.wait_for_timeout(
        500
    )  # the note opens with a Motion spring, which `animations="disabled"` doesn't skip
    await visitor_page.fill("#amount_input", "0.50")
    await visitor_page.click("#create_button")
    await expect(visitor_page.locator("#amount_error")).to_contain_text("$1")
    await run.take_screenshot(visitor_page, moment="visitor_form_refusals")
    await visitor_page.get_by_test_id("quick_amount_1").click()
    await visitor_page.click("#create_button")
    link_url = await run.read_link_from_share_overlay(visitor_page, who="visitor")
    # The overlay says where the money goes and in what, so a wrong paste is caught before sharing.
    await expect(visitor_page.locator("#share_receiver_line")).to_contain_text(receiver_address[-4:])
    await expect(visitor_page.locator("#share_receiver_line")).to_contain_text(f"{NATIVE_SYMBOL}, USDC, USDT")
    # A tap where a coin sits, through the open Drawer, must not reach it: the coin choice is one-way on the server.
    usdc_option = visitor_page.get_by_test_id("coin_option_USDC")
    await expect(usdc_option).to_have_count(1, timeout=30_000)
    usdc_option_box = await usdc_option.bounding_box()
    if usdc_option_box is None:
        raise AssertionError("no box for the USDC coin row")
    await visitor_page.mouse.click(
        usdc_option_box["x"] + usdc_option_box["width"] / 2, usdc_option_box["y"] + usdc_option_box["height"] / 2
    )
    await visitor_page.wait_for_timeout(600)
    CHECKS.require(
        await usdc_option.get_attribute("aria-checked") == "false",
        message="a tap through the share Drawer selected a coin",
    )
    if await visitor_page.get_by_test_id("creator_share_overlay").count() == 0:
        await visitor_page.click("#reopen_share_overlay_button")
        await expect(visitor_page.get_by_test_id("creator_share_overlay")).to_be_visible()
    await PAGES.close_share_overlay_and_check_payer_preview(visitor_page)
    await run.take_screenshot(visitor_page, moment="visitor_payer_preview")
    await usdc_option.click()
    await expect(visitor_page.locator("#pay_with_coin_button")).to_be_disabled()
    await visitor_page.click("#coin_choice_back_button")
    await visitor_page.reload()
    await expect(visitor_page.locator("#reopen_share_overlay_button")).to_be_visible(timeout=30_000)
    CHECKS.require(
        await visitor_page.get_by_test_id("creator_share_overlay").count() == 0,
        message="a reload reopened the share Drawer",
    )
    await visitor_page.go_back()
    await visitor_page.wait_for_url(f"{PUBLIC_BASE_URL}/")
    await expect(visitor_page.locator("#amount_input")).to_have_value("5")
    await expect(visitor_page.locator("#accepted_coins_summary")).to_have_text(f"{NATIVE_SYMBOL}, USDC, USDT")
    CHECKS.require(
        await visitor_page.locator("#receiver_address_input").input_value() == "", message="Back kept the receiver"
    )
    # "Make another" goes back to a form that keeps the receiver.
    await visitor_page.go_forward()
    await visitor_page.click("#reopen_share_overlay_button")
    await visitor_page.click("#make_another_invoice_button")
    await visitor_page.wait_for_url(f"{PUBLIC_BASE_URL}/")
    await expect(visitor_page.locator("#receiver_address_input")).to_have_value(receiver_address)
    await run.take_screenshot(visitor_page, moment="visitor_make_another_keeps_receiver")
    await visitor_context.close()
    unpicked_invoice = await run.stack.api.read_public_invoice(PAGES.read_invoice_id(link_url))
    CHECKS.require(unpicked_invoice["status"] == "awaiting_asset", message="the maker's taps committed a coin")
    CHECKS.require(unpicked_invoice["chain"] is None and unpicked_invoice["asset"] is None,
          message=f"before the pick: network {unpicked_invoice['chain']}, coin {unpicked_invoice['asset']}")  # fmt: skip
    return link_url


async def check_signed_out_operator_destination_invoice_gets_no_float_refund(
    run: BrowserScenarioRun, *, payer_account: LocalAccount
) -> str:
    """Signed out on `/`, a $1 invoice to the operator's own address, overpaid: the float refunds only the operator
    account's own invoices, so the receiver settles and nothing goes back. Returns the invoice id."""
    context = run.stack
    link_url = await create_link_signed_out_on_front_page(
        run, receiver_address=context.operator_destination_address, note="Browser e2e: signed out, one dollar"
    )
    invoice_id = PAGES.read_invoice_id(link_url)
    CHECKS.require(
        await context.database.run_sql(f"SELECT account_id IS NULL FROM invoices WHERE id = '{invoice_id}'") == "t",
        message="a signed-out invoice has an account",
    )
    pick_reply = await context.http_client.post(
        f"{API_URL}/public/invoices/{invoice_id}/payment-option", json={"asset_symbol": NATIVE_SYMBOL}
    )
    CHECKS.require(
        pick_reply.status_code == 200, message=f"pick {NATIVE_SYMBOL}: {pick_reply.status_code} {pick_reply.text}"
    )
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=payer_account.address,
                         to=str(pick_reply.json()["deposit_address"]), value_wei=40 * NATIVE_UNIT_WEI),
    )  # fmt: skip
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="overpaid and swept", signed_out=True,
        condition=lambda current: current["status"] == "overpaid" and context.api.is_last_sweep_final(current),
    )  # fmt: skip
    CHECKS.require(not invoice["refunds"], message=f"a signed-out invoice got a float refund: {invoice['refunds']}")
    refund_offer = dict(invoice["refund_offer"])  # ty: ignore[no-matching-overload]
    CHECKS.require(
        refund_offer["unavailable_reason"] == "receiver_settles", message=f"signed-out refund offer: {refund_offer}"
    )
    return invoice_id


async def scenario_overpaid_refunded_by_itself(context: ForkStack, *, browser: Browser) -> dict[str, object]:
    """The account's $1 invoice on `/` to the operator's own address (only the operator account's own invoices paying
    it get float refunds); the payer picks POL, overpays and the excess comes back by itself. The same invoice made
    signed out is overpaid too and gets nothing back: the receiver settles."""
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="overpaid_refund")
    payer_account = PAYER_ACCOUNTS[2]
    destination = context.operator_destination_address
    signed_out_invoice_id = await check_signed_out_operator_destination_invoice_gets_no_float_refund(
        run, payer_account=payer_account
    )
    destination_balance_before = await context.chain.read_native_balance(destination)
    link_url = await create_link_on_account_page(
        run,
        AccountFormEntry(currency="USD", amount="1", assets=[NATIVE_SYMBOL, "USDC", "USDT"],
                         destination_address=destination, note="Browser e2e: one dollar"),
    )  # fmt: skip
    invoice_id = PAGES.read_invoice_id(link_url)
    wallet = InjectedBrowserWallet(chain=context.chain, account=payer_account)
    payer_page = run.watch_page(await (await run.open_payer_context(wallet)).new_page())
    await payer_page.goto(link_url)
    await expect(PAGES.find_status_title(payer_page)).to_have_text("Choose how to pay", timeout=30_000)
    await check_payer_sees_no_maker_marks(payer_page)
    offered_assets = [
        option["asset"]["symbol"]
        for option in (await context.api.read_public_invoice(invoice_id))["payment_options"]  # ty: ignore[not-iterable]
    ]
    CHECKS.require(
        offered_assets == [NATIVE_SYMBOL, "USDC", "USDT"],
        message=f"the invoice offers {offered_assets}, the form ticked {NATIVE_SYMBOL}, USDC, USDT",
    )
    CHECKS.require(
        await payer_page.get_by_test_id(re.compile(r"^coin_option_")).count() == len(offered_assets),
        message="coin rows differ",
    )
    await run.take_screenshot(payer_page, moment="payer_choose_coin")
    # Picking only selects; the forward button commits, back deselects.
    await payer_page.get_by_test_id("coin_option_USDC").click()
    await payer_page.click("#coin_choice_back_button")
    await expect(payer_page.locator("#pay_with_coin_button")).to_have_count(0)
    await payer_page.get_by_test_id("coin_option_POL").click()
    await PAGES.expect_pay_with_coin_button_text(payer_page, asset_symbol=NATIVE_SYMBOL)
    await run.take_screenshot(payer_page, moment="payer_coin_selected")
    await payer_page.click("#pay_with_coin_button")
    await PAGES.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
    # That tap confirmed the coin and network: the send screen, no second question.
    await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)
    invoice = await context.api.read_public_invoice(invoice_id)
    amount_due_wei = context.chain.to_base_units(str(invoice["amount_due"]), decimals=18)
    paid_wei = 40 * NATIVE_UNIT_WEI
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=payer_account.address, to=str(invoice["deposit_address"]),
                         value_wei=paid_wei),
    )  # fmt: skip
    payer_balance_before_refund = await context.chain.read_native_balance(payer_account.address)
    await PAGES.wait_for_status(payer_page, title="Paid")
    expected_refund_wei = paid_wei - amount_due_wei
    # One sentence on the extra, ending on where it went and linked to the refund once it is final.
    await expect(payer_page.get_by_test_id("invoice_refund_note")).to_have_text(
        re.compile(rf"^[\d,]+\.\d+ {NATIVE_SYMBOL} extra went back to {re.escape(payer_account.address[:6])}"),
        timeout=PAGE_STATUS_TIMEOUT_MILLISECONDS,
    )
    await expect(payer_page.get_by_test_id("invoice_refund_note_refund_link")).to_be_visible()
    CHECKS.require(
        await payer_page.locator("#refund_request_button").count() == 0,
        message="an automatic refund offered a signing button",
    )
    CHECKS.require(
        not wallet.signed_messages, message=f"the wallet was asked to sign {len(wallet.signed_messages)} messages"
    )
    await run.take_screenshot(payer_page, moment="payer_refund_sent")
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final refund", condition=context.api.is_last_refund_final, signed_out=True
    )
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final sweep", condition=context.api.is_last_sweep_final, signed_out=True
    )
    refunded_wei = await context.chain.read_native_balance(payer_account.address) - payer_balance_before_refund
    destination_balance = await context.chain.read_native_balance(destination) - destination_balance_before
    # A USD invoice keeps the dollar amount's exact worth, a hair under the rounded-up amount_due.
    recorded_refund_wei = context.chain.to_base_units(str(invoice["refunds"][0]["amount"]), decimals=18)
    CHECKS.require(
        refunded_wei == recorded_refund_wei,
        message=f"payer got {refunded_wei} wei back, the refund says {recorded_refund_wei}",
    )
    CHECKS.require(abs(refunded_wei - expected_refund_wei) * 1000 <= amount_due_wei,
          message=f"refund {refunded_wei} wei is off the excess {expected_refund_wei} by over 0.1% of the amount due")  # fmt: skip
    CHECKS.require(
        destination_balance == paid_wei, message=f"destination got {destination_balance} wei, wanted {paid_wei}"
    )
    account_event_types = await context.database.wait_for_account_events(
        invoice_id, expected_types={"invoice.overpaid", "invoice.swept", "invoice.refunded"}
    )
    run.check_no_page_errors()
    await payer_page.context.close()
    return {"invoice_id": invoice_id, "status": invoice["status"], "paid_wei": paid_wei, "refunded_wei": refunded_wei,
            "refunds": invoice["refunds"], "refund_offer_after": invoice["refund_offer"],
            "destination_wei": destination_balance, "account_events": account_event_types,
            "signed_out_invoice_id": signed_out_invoice_id, "screenshots": run.screenshot_paths}  # fmt: skip


async def check_account_refund_offer_asks_first(
    run: BrowserScenarioRun, *, invoice_id: str, payer_address: str
) -> None:
    """On /activity (desktop, so a Dialog) the underpaid invoice past its window is under "Needs you"; its "Resolve"
    opens the invoice's overlay, which offers exactly the API's refund senders, and a tap on one asks in an AlertDialog
    first; "Keep it" refunds nothing (the payer asks for it from the page next)."""
    account_page = await run.open_account_page()
    await account_page.goto(f"{PUBLIC_BASE_URL}/activity")
    needs_you_row = account_page.locator(f'[data-testid="needs_you_row"][data-invoice-id="{invoice_id}"]')
    await expect(needs_you_row).to_contain_text("Underpaid. Accept what arrived or refund it.", timeout=30_000)
    await run.take_screenshot(account_page, moment="account_needs_you")
    await needs_you_row.get_by_test_id("resolve_needs_you_button").click()
    invoice_overlay = account_page.get_by_role("dialog")
    await expect(invoice_overlay).to_be_visible(timeout=30_000)
    refund_sender_buttons = invoice_overlay.get_by_test_id("refund_sender_button")
    await expect(refund_sender_buttons).to_have_count(1)
    await expect(refund_sender_buttons.first).to_contain_text(f"Refund 20.00 {NATIVE_SYMBOL} to {payer_address[:6]}")
    await refund_sender_buttons.first.click()
    refund_confirm = account_page.get_by_role("alertdialog")
    await expect(refund_confirm).to_contain_text(f"Refund 20.00 {NATIVE_SYMBOL} to")
    await run.take_screenshot(account_page, moment="account_refund_asks_first")
    await refund_confirm.get_by_role("button", name="Keep it").click()
    await expect(refund_confirm).to_have_count(0)
    await account_page.context.close()


async def scenario_underpaid_refund_requested_on_page_after_the_window(
    context: ForkStack, *, browser: Browser
) -> dict[str, object]:
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="underpaid_refund")
    payer_account = PAYER_ACCOUNTS[3]
    destination = context.operator_destination_address
    destination_balance_before = await context.chain.read_native_balance(destination)
    link_url = await create_link_on_account_page(
        run,
        AccountFormEntry(currency=NATIVE_SYMBOL, amount="40", assets=[NATIVE_SYMBOL], destination_address=destination,
                       note=f"Browser e2e: forty {NATIVE_SYMBOL}"),
    )  # fmt: skip
    invoice_id = PAGES.read_invoice_id(link_url)
    invoice = await context.api.read_public_invoice(invoice_id)
    wallet = InjectedBrowserWallet(chain=context.chain, account=payer_account)
    payer_page = run.watch_page(await (await run.open_payer_context(wallet)).new_page())
    await payer_page.goto(link_url)
    await PAGES.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
    await confirm_coin_and_network(payer_page, asset_symbol=NATIVE_SYMBOL)
    paid_wei = 20 * NATIVE_UNIT_WEI
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=payer_account.address, to=str(invoice["deposit_address"]),
                         value_wei=paid_wei),
    )  # fmt: skip
    await PAGES.wait_for_status(payer_page, title="Underpaid")
    # Inside the payment window the underpaid screen asks only for the rest: no refund button and no refund line.
    await expect(payer_page.get_by_test_id("invoice_underpaid_line")).to_contain_text(
        f"{NATIVE_SYMBOL} arrived.", timeout=30_000
    )
    CHECKS.require(
        await payer_page.get_by_test_id("invoice_refund_note").count() == 0,
        message="a refund line shows inside the payment window",
    )
    CHECKS.require(
        await payer_page.locator("#refund_request_button").count() == 0,
        message="a refund is offered inside the payment window",
    )
    await run.take_screenshot(payer_page, moment="payer_underpaid_window_open")
    # The fork cannot wait out a real window; the window ends in the database instead.
    await context.database.run_sql(
        f"UPDATE invoices SET expires_at = now() - interval '1 second' WHERE id = '{invoice_id}'"
    )
    refund_request_button = payer_page.locator("#refund_request_button")
    await expect(refund_request_button).to_have_text("Get my money back", timeout=30_000)
    await run.take_screenshot(payer_page, moment="payer_refund_offer")
    await check_account_refund_offer_asks_first(run, invoice_id=invoice_id, payer_address=payer_account.address)
    payer_balance_before_refund = await context.chain.read_native_balance(payer_account.address)
    await refund_request_button.click()
    # Once asked, the page says where the money goes and offers nothing to pay with: no "Refresh price", no wallet
    # payment, until the watcher closes it as Refunded (which may already have happened on a fast fork).
    await expect(PAGES.find_status_title(payer_page)).to_have_text(
        re.compile(r"^(Refund on its way|Refunded)$"), timeout=30_000
    )
    if await PAGES.find_status_title(payer_page).inner_text() == "Refund on its way":
        await expect(payer_page.get_by_test_id("invoice_refund_underway_line")).to_contain_text(
            f"Your 20.00 {NATIVE_SYMBOL} is on its way back to {payer_account.address[:6]}"
        )
    for payment_control in ("#refresh_price_button", "#pay_with_wallet_button", "#refund_request_button"):
        CHECKS.require(
            await payer_page.locator(payment_control).count() == 0,
            message=f"{payment_control} still shows after the refund request",
        )
    CHECKS.require(len(wallet.signed_messages) == 1, message=f"wallet signed {len(wallet.signed_messages)} messages")
    CHECKS.require(
        invoice_id in wallet.signed_messages[0], message="the signed refund message does not name the invoice"
    )
    await payer_page.wait_for_timeout(600)  # the screen's fade-in (Motion, not CSS) settles before the shot
    await run.take_screenshot(payer_page, moment="payer_refund_requested")
    await PAGES.wait_for_status(payer_page, title="Refunded")
    await expect(payer_page.get_by_test_id("invoice_closed_line")).to_have_text(
        f"Your 20.00 {NATIVE_SYMBOL} went back to {payer_account.address[:6]}…{payer_account.address[-4:]}",
        timeout=PAGE_STATUS_TIMEOUT_MILLISECONDS,
    )
    await expect(payer_page.get_by_test_id("invoice_closed_line_refund_link")).to_be_visible()
    await run.take_screenshot(payer_page, moment="payer_refund_sent")
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final refund", condition=context.api.is_last_refund_final
    )
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final sweep", condition=context.api.is_last_sweep_final
    )
    refunded_wei = await context.chain.read_native_balance(payer_account.address) - payer_balance_before_refund
    destination_balance = await context.chain.read_native_balance(destination) - destination_balance_before
    CHECKS.require(refunded_wei == paid_wei, message=f"payer got {refunded_wei} wei back, wanted {paid_wei}")
    CHECKS.require(
        destination_balance == paid_wei, message=f"destination got {destination_balance} wei, wanted {paid_wei}"
    )
    run.check_no_page_errors()
    await payer_page.context.close()
    return {"invoice_id": invoice_id, "status": invoice["status"], "refunded_wei": refunded_wei,
            "refunds": invoice["refunds"], "destination_wei": destination_balance,
            "screenshots": run.screenshot_paths}  # fmt: skip


async def take_slot_on_link_page(payer_page: Page, *, link_url: str, asset_symbol: str) -> str:
    """The payer's way through /l/: pick the coin, "Pay 2.00 X on Polygon" (the one tap that takes the slot and
    confirms the coin and network), land on the invoice's send screen. Returns its id."""
    await payer_page.goto(link_url)
    await expect(payer_page.get_by_test_id("payment_link_status")).to_have_text("Choose how to pay", timeout=30_000)
    await payer_page.get_by_test_id(f"coin_option_{asset_symbol}").click()
    await PAGES.expect_pay_with_coin_button_text(payer_page, asset_symbol=asset_symbol)
    await payer_page.click("#pay_with_coin_button")
    await payer_page.wait_for_url(re.compile(r"/i/inv_"))
    await PAGES.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
    await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)
    return PAGES.read_invoice_id(payer_page.url)


async def read_payment_link(context: ForkStack, *, payment_link_id: str) -> dict[str, object]:
    reply = await context.http_client.get(
        f"{API_URL}/payment-links/{payment_link_id}", headers=context.api.account_headers
    )
    reply.raise_for_status()
    return reply.json()


async def request_last_slot_twice_at_once(context: ForkStack, payment_link_id: str) -> list[httpx.Response]:
    """Two payers' slot requests released together by a barrier, each on its own connection."""
    slot_url = f"{API_URL}/public/payment-links/{payment_link_id}/invoices"
    return await context.api.post_at_once([(slot_url, {"asset_symbol": "USDC"}), (slot_url, {"asset_symbol": "USDC"})])


async def scenario_quantity_link_two_payers_then_sold_out(context: ForkStack, *, browser: Browser) -> dict[str, object]:
    """5. The account makes a quantity-2 link on /; payer A picks USDC and pays from the wallet, payer B picks POL
    and pays; a third payer sees "Sold out" and the API refuses 409 `sold_out`; /activity's Links tab says "Sold 2 of
    2" with both payers. Race: on a quantity-1 link two slot requests at once get exactly one invoice and one 409; the
    page says "All taken for now"; the account closes that link from /activity and the page says "Link closed"."""
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="quantity_link")
    usdc_payer, pol_payer = PAYER_ACCOUNTS[4], PAYER_ACCOUNTS[5]
    await context.chain.fund_with_usdc(usdc_payer.address, base_units=20 * USDC_BASE_UNITS)
    destination = context.accounts.create().address
    destination_pol_before = await context.chain.read_native_balance(destination)
    note = "Browser e2e: sticker pack, 2 for sale"

    # The maker: / with "How many payers" 2 lands on /l/... under the share overlay; the maker's own tap cannot buy.
    account_page = await run.open_account_page()
    await fill_account_form(run, account_page=account_page, entry=AccountFormEntry(
        currency="USD", amount="2", assets=[NATIVE_SYMBOL, "USDC"], destination_address=destination, note=note, quantity=2,
    ))  # fmt: skip
    await expect(account_page.locator("#create_button")).to_have_text("Create link for 2")
    await account_page.click("#create_button")
    link_url = await run.read_link_from_share_overlay(account_page, who="account", link_path_pattern=r"/l/lnk_")
    await PAGES.close_share_overlay_and_check_payer_preview(account_page)
    await account_page.get_by_test_id("coin_option_USDC").click()
    await expect(account_page.locator("#pay_with_coin_button")).to_be_disabled()
    await account_page.context.close()
    payment_link_id = link_url.rsplit("/", 1)[-1]
    payment_link = await read_payment_link(context, payment_link_id=payment_link_id)
    CHECKS.require(
        payment_link["quantity"] == 2 and payment_link["slots_left"] == 2, message=f"new link {payment_link}"
    )
    CHECKS.require(
        payment_link["destination_address"] == destination,
        message=f"link destination {payment_link['destination_address']}",
    )
    CHECKS.require(payment_link["status"] == "open", message=f"new link status {payment_link['status']}")

    # Payer A: USDC from the wallet button.
    usdc_wallet = InjectedBrowserWallet(chain=context.chain, account=usdc_payer)
    usdc_payer_page = run.watch_page(await (await run.open_payer_context(usdc_wallet)).new_page())
    await usdc_payer_page.goto(link_url)
    await expect(usdc_payer_page.get_by_test_id("payment_link_slots_left")).to_have_text("2 of 2 left", timeout=30_000)
    await expect(usdc_payer_page.get_by_test_id("payment_link_note")).to_have_text(note)
    CHECKS.require(
        await usdc_payer_page.locator("#payer_preview_bar").count() == 0, message="a payer sees the maker's preview bar"
    )
    CHECKS.require(
        not await PAGES.scrolls_sideways(usdc_payer_page), message="the link page scrolls sideways at 390 px"
    )
    await run.take_screenshot(usdc_payer_page, moment="payer_link_open")
    usdc_invoice_id = await take_slot_on_link_page(usdc_payer_page, link_url=link_url, asset_symbol="USDC")
    await usdc_payer_page.click("#pay_with_wallet_button")
    await PAGES.wait_for_status(usdc_payer_page, title="Paid")
    # Back on the link: the payer's own invoice again, not a second slot.
    await usdc_payer_page.go_back()
    await expect(usdc_payer_page.get_by_test_id("payment_link_status")).to_have_text(
        "You started paying", timeout=30_000
    )
    await expect(usdc_payer_page.locator("#payment_link_continue_button")).to_be_visible()
    await usdc_payer_page.context.close()

    # Payer B: POL, one slot left.
    pol_wallet = InjectedBrowserWallet(chain=context.chain, account=pol_payer)
    pol_payer_page = run.watch_page(await (await run.open_payer_context(pol_wallet)).new_page())
    await pol_payer_page.goto(link_url)
    await expect(pol_payer_page.get_by_test_id("payment_link_slots_left")).to_have_text("1 of 2 left", timeout=30_000)
    await pol_payer_page.get_by_test_id("coin_option_POL").click()
    await run.take_screenshot(pol_payer_page, moment="payer_link_coin_picked")
    pol_invoice_id = await take_slot_on_link_page(pol_payer_page, link_url=link_url, asset_symbol=NATIVE_SYMBOL)
    await pol_payer_page.click("#pay_with_wallet_button")
    await PAGES.wait_for_status(pol_payer_page, title="Paid")
    await pol_payer_page.context.close()

    usdc_invoice, usdc_events = await check_paid_and_swept(
        context, usdc_invoice_id, expected_event_types={"invoice.paid", "invoice.swept"}
    )
    pol_invoice, pol_events = await check_paid_and_swept(
        context, pol_invoice_id, expected_event_types={"invoice.paid", "invoice.swept"}
    )
    for payer_invoice in (usdc_invoice, pol_invoice):
        CHECKS.require(
            payer_invoice["payment_link_id"] == payment_link_id,
            message=f"invoice link {payer_invoice['payment_link_id']}",
        )
        CHECKS.require(payer_invoice["status"] == "paid", message=f"payer invoice status {payer_invoice['status']}")
        CHECKS.require(
            dict(payer_invoice["price"])["amount"] == "2.00",  # ty: ignore[no-matching-overload]
            message=f"payer invoice price {payer_invoice['price']}",
        )
    destination_usdc = await context.chain.read_usdc_balance(destination)
    destination_pol = await context.chain.read_native_balance(destination) - destination_pol_before
    CHECKS.require(destination_usdc == context.chain.to_base_units(str(usdc_invoice["amount_due"]), decimals=6),
          message=f"destination holds {destination_usdc} USDC base units")  # fmt: skip
    CHECKS.require(destination_pol == context.chain.to_base_units(str(pol_invoice["amount_due"]), decimals=18),
          message=f"destination got {destination_pol} wei")  # fmt: skip

    # A third payer: sold out, on the page and from the API.
    for color_scheme in ("light", "dark"):
        late_payer_page = await run.open_phone_page(color_scheme=color_scheme)
        await late_payer_page.goto(link_url)
        await expect(late_payer_page.get_by_test_id("payment_link_status")).to_have_text("Sold out", timeout=30_000)
        CHECKS.require(
            await late_payer_page.get_by_test_id("coin_option_USDC").count() == 0, message="a sold-out link shows coins"
        )
        await run.take_screenshot(late_payer_page, moment=f"payer_link_sold_out_{color_scheme}")
        await late_payer_page.context.close()
    sold_out_reply = await context.http_client.post(
        f"{API_URL}/public/payment-links/{payment_link_id}/invoices", json={"asset_symbol": "USDC"}
    )
    CHECKS.require(sold_out_reply.status_code == 409 and sold_out_reply.json()["code"] == "sold_out",
          message=f"a fourth slot answered {sold_out_reply.status_code} {sold_out_reply.text}")  # fmt: skip
    payment_link = await read_payment_link(context, payment_link_id=payment_link_id)
    CHECKS.require(
        payment_link["status"] == "sold_out" and payment_link["paid_count"] == 2, message=f"sold link {payment_link}"
    )
    link_invoices = await context.api.read_list_pages(
        f"/payment-links/{payment_link_id}/invoices", headers=context.api.account_headers, limit=1, page_count=3
    )
    CHECKS.require({link_invoice["id"] for link_invoice in link_invoices} == {usdc_invoice_id, pol_invoice_id},
          message=f"link invoices {link_invoices}")  # fmt: skip

    # The account's Links tab, at phone width.
    for color_scheme in ("light", "dark"):
        activity_page = await run.open_phone_page(color_scheme=color_scheme, signed_in=True)
        await activity_page.goto(f"{PUBLIC_BASE_URL}/activity")
        await activity_page.click("#payment_links_tab")
        link_row_sales = activity_page.get_by_test_id("payment_link_row_sales").first
        await expect(link_row_sales).to_contain_text("Sold 2 of 2", timeout=30_000)
        await run.take_screenshot(activity_page, moment=f"account_links_tab_{color_scheme}")
        await activity_page.get_by_test_id("payment_link_row").first.click()
        await expect(activity_page.locator("#payment_link_invoice_list > *")).to_have_count(2, timeout=30_000)
        await PAGES.check_open_sheets_fit_the_screen(activity_page, what="the link Drawer on /activity")
        await run.take_screenshot(activity_page, moment=f"account_link_drawer_{color_scheme}")
        await activity_page.context.close()

    # The race: two payers ask for the only slot of a quantity-1 link at the same moment.
    race_link_reply = await context.http_client.post(
        f"{API_URL}/payment-links",
        headers=context.api.account_headers,
        json={"price": {"amount": "1", "currency": "USD"}, "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]}, "quantity": 1,
              "destination_address": destination, "note": "Browser e2e: the last one"},
    )  # fmt: skip
    race_link_reply.raise_for_status()
    race_link_id = str(race_link_reply.json()["id"])
    race_replies = await request_last_slot_twice_at_once(context, race_link_id)
    race_statuses = sorted(reply.status_code for reply in race_replies)
    context.log.write(
        "quantity_link_race", statuses=race_statuses, codes=[reply.json().get("code") for reply in race_replies]
    )
    CHECKS.require(race_statuses == [201, 409], message=f"two requests for the last slot answered {race_statuses}")
    CHECKS.require(next(reply for reply in race_replies if reply.status_code == 409).json()["code"] == "sold_out",
          message="the losing slot request was not refused as sold_out")  # fmt: skip
    race_invoice_count = await context.database.run_sql(
        f"SELECT count(*) FROM invoices WHERE payment_link_id = '{race_link_id}'"  # noqa: S608
    )
    CHECKS.require(race_invoice_count == "1", message=f"the race link has {race_invoice_count} invoices, wanted 1")
    race_link_url = f"{PUBLIC_BASE_URL}/l/{race_link_id}"
    race_payer_page = await run.open_phone_page()
    await race_payer_page.goto(race_link_url)
    await expect(race_payer_page.get_by_test_id("payment_link_status")).to_have_text(
        "All taken for now", timeout=30_000
    )
    await run.take_screenshot(race_payer_page, moment="payer_link_all_taken")

    # The account closes it from /activity (after the confirm); the payer page then says so.
    closing_page = await run.open_phone_page(signed_in=True)
    await closing_page.goto(f"{PUBLIC_BASE_URL}/activity")
    await closing_page.click("#payment_links_tab")
    await closing_page.get_by_test_id("payment_link_row").filter(has_text="the last one").click()
    await closing_page.click("#close_payment_link_button")
    await run.take_screenshot(closing_page, moment="account_link_close_confirm")
    await closing_page.click("#confirm_close_payment_link_button")
    await expect(closing_page.get_by_test_id("payment_link_row").filter(has_text="the last one")).to_contain_text(
        "Closed", timeout=30_000
    )
    await closing_page.context.close()
    await race_payer_page.reload()
    await expect(race_payer_page.get_by_test_id("payment_link_status")).to_have_text("Link closed", timeout=30_000)
    await race_payer_page.context.close()
    closed_reply = await context.http_client.post(
        f"{API_URL}/public/payment-links/{race_link_id}/invoices", json={"asset_symbol": "USDC"}
    )
    CHECKS.require(closed_reply.status_code == 409 and closed_reply.json()["code"] == "payment_link_closed",
          message=f"a closed link answered {closed_reply.status_code} {closed_reply.text}")  # fmt: skip
    run.check_no_page_errors()
    return {"payment_link_id": payment_link_id, "invoices": [usdc_invoice_id, pol_invoice_id],
            "usdc_events": usdc_events, "pol_events": pol_events, "destination_usdc_base_units": destination_usdc,
            "destination_pol_wei": destination_pol, "race_link_id": race_link_id, "race_statuses": race_statuses,
            "screenshots": run.screenshot_paths}  # fmt: skip


def find_final_stray_refund(invoice: dict[str, object], *, asset_symbol: str) -> dict[str, object] | None:
    refunds = invoice["refunds"]
    if not isinstance(refunds, list):
        return None
    return next(
        (refund for refund in refunds if refund["asset_symbol"] == asset_symbol and refund["status"] == "final"), None
    )


async def wait_for_final_stray_payments(context: ForkStack, invoice_id: str, *, description: str) -> dict[str, object]:
    return await context.api.wait_for_invoice(
        invoice_id, description=description,
        condition=lambda current: bool(current["stray_payments"]) and all(
            stray["is_final"] for stray in current["stray_payments"]  # ty: ignore[not-iterable]
        ),
    )  # fmt: skip


async def scenario_wrong_coin_shown_and_sent_back(context: ForkStack, *, browser: Browser) -> dict[str, object]:
    """6. INC-001: a 25 USD invoice in USDC only, to the operator's address; the payer sends 50.25 POL instead.
    Within seconds the payer page says so in a calm Alert, the invoice stays awaiting payment with nothing received;
    once final the POL goes back to the payer by itself, in full (the float pays the gas), and the account sees
    "Wrong coin received" on /activity with no button to press. Once the invoice expires the rescan sweeps the POL to
    the receiver, not flagged late, and the sweep shows with its coin. Then INC-001 as it happened: POL into a closed
    deposit is swept as late money, and the operator's `record-stray-payment-from-transaction` records it so it goes
    back by itself, once only. Last, an invoice to someone else's address: nothing goes back, the API refuses a
    refund, and both pages say the seller settles it."""
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="wrong_coin")
    payer_account = PAYER_ACCOUNTS[6]
    destination = context.operator_destination_address
    destination_balance_before = await context.chain.read_native_balance(destination)
    note = f"Browser e2e: 25 USDC, paid in {NATIVE_SYMBOL}"
    invoice = await context.api.create_invoice(amount="25", currency="USD", asset_symbols=["USDC"], destination_address=destination,
                             note=note)  # fmt: skip
    invoice_id = str(invoice["id"])
    wallet = InjectedBrowserWallet(chain=context.chain, account=payer_account)
    payer_page = run.watch_page(await (await run.open_payer_context(wallet)).new_page())
    await payer_page.goto(f"{PUBLIC_BASE_URL}/i/{invoice_id}")
    await PAGES.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
    await confirm_coin_and_network(payer_page, asset_symbol="USDC")
    await expect(payer_page.get_by_test_id("invoice_crypto_symbol")).to_have_text("USDC")

    stray_amount_text = "50.25"
    stray_wei = context.chain.to_base_units(stray_amount_text, decimals=18)
    payer_balance_before_send = await context.chain.read_native_balance(payer_account.address)
    stray_transaction_hash = await context.chain.send_transaction(
        sender=payer_account.address, to=str(invoice["deposit_address"]), value_wei=stray_wei
    )
    sent_at = time.monotonic()
    receipt = await context.chain.wait_for_receipt(stray_transaction_hash)
    gas_paid_wei = int(receipt["gasUsed"], 16) * int(receipt["effectiveGasPrice"], 16)
    stray_line = payer_page.get_by_test_id("invoice_stray_payment_line")
    # The fork finalizes within seconds, so the refund may already be final by the first poll.
    await expect(stray_line).to_have_text(
        re.compile(
            rf"^We got {re.escape(stray_amount_text)} {NATIVE_SYMBOL}\. This link takes USDC only, so it(?:'s being| was) sent back "
            r"to the address it came from\.$"
        ),
        timeout=30_000,
    )
    seconds_until_shown = round(time.monotonic() - sent_at, 1)
    CHECKS.require(seconds_until_shown <= 15, message=f"the wrong-coin Alert took {seconds_until_shown} s")
    CHECKS.require(
        await PAGES.find_status_title(payer_page).inner_text() == "Awaiting payment",
        message="the wrong coin changed the payer screen",
    )
    CHECKS.require(not await PAGES.scrolls_sideways(payer_page), message="the payer page scrolls sideways at 390 px")
    await run.take_screenshot(payer_page, moment="payer_wrong_coin_alert")

    invoice = await wait_for_final_stray_payments(context, invoice_id, description="final stray payment")
    stray_payments = list(invoice["stray_payments"])  # ty: ignore[invalid-argument-type]
    CHECKS.require(len(stray_payments) == 1, message=f"stray payments {stray_payments}")
    stray_payment = dict(stray_payments[0])  # ty: ignore[no-matching-overload]
    CHECKS.require(
        stray_payment["asset_symbol"] == NATIVE_SYMBOL
        and stray_payment["amount"] == stray_amount_text
        and stray_payment["from_address"] == payer_account.address
        and stray_payment["transaction_hash"] == stray_transaction_hash
        and stray_payment["refund_handling"] == "automatic",
        message=f"stray payment {stray_payment}",
    )
    CHECKS.require(invoice["status"] == "awaiting_payment" and invoice["amount_received"] == "0",
          message=f"the wrong coin counted: status {invoice['status']}, received {invoice['amount_received']}")  # fmt: skip
    CHECKS.require(
        not invoice["payments"] and not invoice["has_late_payment"], message=f"payments {invoice['payments']}"
    )

    # Back by itself once final: nobody presses anything.
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final automatic stray refund",
        condition=lambda current: find_final_stray_refund(current, asset_symbol=NATIVE_SYMBOL) is not None,
    )  # fmt: skip
    stray_refund = find_final_stray_refund(invoice, asset_symbol=NATIVE_SYMBOL) or {}
    pol_refunds = [refund for refund in invoice["refunds"] if refund["asset_symbol"] == NATIVE_SYMBOL]  # ty: ignore[not-iterable]
    CHECKS.require(len(pol_refunds) == 1, message=f"{NATIVE_SYMBOL} refunds {pol_refunds}")
    payer_net_wei = await context.chain.read_native_balance(payer_account.address) - payer_balance_before_send
    CHECKS.require(payer_net_wei == -gas_paid_wei,
          message=f"the payer is down {-payer_net_wei} wei, only its own gas {gas_paid_wei} expected")  # fmt: skip
    CHECKS.require(stray_refund["to_address"] == payer_account.address and stray_refund["amount"] == stray_amount_text,
          message=f"stray refund {stray_refund}")  # fmt: skip
    CHECKS.require(invoice["status"] == "awaiting_payment" and invoice["amount_received"] == "0",
          message=f"the refund changed the invoice: {invoice['status']}, {invoice['amount_received']}")  # fmt: skip
    await expect(stray_line).to_have_text(
        f"We got {stray_amount_text} {NATIVE_SYMBOL}. This link takes USDC only, so it was sent back to the address it came from.",
        timeout=30_000,
    )
    await expect(payer_page.get_by_test_id("invoice_refund_row")).to_contain_text(stray_amount_text)
    await expect(PAGES.find_status_title(payer_page)).to_have_text("Awaiting payment")
    await run.take_screenshot(payer_page, moment="payer_wrong_coin_sent_back")
    await context.database.wait_for_account_events(
        invoice_id, expected_types={"invoice.stray_payment", "invoice.refunded"}
    )

    # The account, on a phone: the event and the invoice's Drawer say what happened; nothing to press.
    activity_page = await run.open_phone_page(signed_in=True)
    await activity_page.goto(f"{PUBLIC_BASE_URL}/activity")
    await activity_page.get_by_role("tab", name="Updates").click()
    await expect(activity_page.locator("#event_list")).to_contain_text("Wrong coin received", timeout=30_000)
    await run.take_screenshot(activity_page, moment="account_wrong_coin_event")
    await activity_page.get_by_role("tab", name="Invoices").click()
    await activity_page.locator("#invoice_list button", has_text=note).first.click()
    invoice_overlay = activity_page.get_by_test_id("invoice_actions_overlay")
    await expect(invoice_overlay.get_by_test_id("invoice_stray_payment_block")).to_contain_text(
        f"{stray_amount_text} {NATIVE_SYMBOL} from {payer_account.address[:6]}", timeout=30_000
    )
    await PAGES.check_open_sheets_fit_the_screen(activity_page, what="the invoice Drawer on /activity")
    await expect(invoice_overlay.get_by_test_id("stray_refund_handling_line")).to_have_text(
        "Sent back to the wallet it came from."
    )
    await activity_page.wait_for_timeout(600)  # the Drawer's slide settles before the shot
    await run.take_screenshot(activity_page, moment="account_wrong_coin_drawer")
    await activity_page.context.close()

    # Closed by the clock, the stray POL goes to the receiver; recorded while live, so it is not late money.
    await context.database.run_sql(
        f"UPDATE invoices SET expires_at = now() - interval '1 second' WHERE id = '{invoice_id}'"
    )
    invoice = await context.api.wait_for_invoice(
        invoice_id, description=f"stray {NATIVE_SYMBOL} swept",
        condition=lambda current: any(
            sweep["status"] == "final" and sweep["asset_symbol"] == NATIVE_SYMBOL
            for sweep in current["sweeps"]  # ty: ignore[not-iterable]
        ),
    )  # fmt: skip
    pol_sweeps = [sweep for sweep in invoice["sweeps"] if sweep["asset_symbol"] == NATIVE_SYMBOL]  # ty: ignore[not-iterable]
    CHECKS.require(pol_sweeps[0]["amount"] == stray_amount_text, message=f"{NATIVE_SYMBOL} sweeps {pol_sweeps}")
    CHECKS.require(
        dict(invoice["stray_payments"][0])["is_swept"] is True,  # ty: ignore[not-subscriptable]
        message=f"stray payments {invoice['stray_payments']}",
    )
    CHECKS.require(invoice["status"] == "expired" and not invoice["has_late_payment"],
          message=f"after the sweep: {invoice['status']}, has_late_payment {invoice['has_late_payment']}")  # fmt: skip
    destination_gain = await context.chain.read_native_balance(destination) - destination_balance_before
    CHECKS.require(
        destination_gain == stray_wei,
        message=f"the receiver got {destination_gain} wei, the stray {NATIVE_SYMBOL} was {stray_wei}",
    )
    await PAGES.wait_for_status(payer_page, title="Expired")
    await expect(stray_line).to_contain_text("so it was sent back to the address it came from.")
    await payer_page.context.close()
    account_event_types = await context.database.wait_for_account_events(
        invoice_id, expected_types={"invoice.stray_payment", "invoice.refunded", "invoice.expired",
                                             "invoice.swept"},
    )  # fmt: skip
    CHECKS.require("invoice.late_payment" not in account_event_types, message=f"events {account_event_types}")

    # INC-001 as it happened: POL into a deposit the watcher no longer reads is swept as late money, unseen as stray;
    # the operator records it from its transaction hash and it goes back by itself, once.
    late_payer = PAYER_ACCOUNTS[8]
    closed_invoice = await context.api.create_invoice(amount="25", currency="USD", asset_symbols=["USDC"],
                                    destination_address=destination, note="Browser e2e: INC-001 replay")  # fmt: skip
    closed_invoice_id = str(closed_invoice["id"])
    await context.database.run_sql(
        f"UPDATE invoices SET expires_at = now() - interval '1 second' WHERE id = '{closed_invoice_id}'"
    )
    await context.api.wait_for_invoice(closed_invoice_id, description="expired",
                     condition=lambda current: current["status"] == "expired")  # fmt: skip
    late_amount_wei = context.chain.to_base_units("30", decimals=18)
    late_payer_balance_before = await context.chain.read_native_balance(late_payer.address)
    late_transaction_hash = await context.chain.send_transaction(sender=late_payer.address,
                                             to=str(closed_invoice["deposit_address"]), value_wei=late_amount_wei)  # fmt: skip
    late_receipt = await context.chain.wait_for_receipt(late_transaction_hash)
    late_gas_wei = int(late_receipt["gasUsed"], 16) * int(late_receipt["effectiveGasPrice"], 16)
    closed_invoice = await context.api.wait_for_invoice(
        closed_invoice_id, description=f"late {NATIVE_SYMBOL} swept",
        condition=lambda current: current["has_late_payment"] is True and any(
            sweep["status"] == "final" and sweep["asset_symbol"] == NATIVE_SYMBOL
            for sweep in current["sweeps"]  # ty: ignore[not-iterable]
        ),
    )  # fmt: skip
    CHECKS.require(not closed_invoice["stray_payments"] and not closed_invoice["refunds"],
          message=f"before the CLI: {closed_invoice['stray_payments']} {closed_invoice['refunds']}")  # fmt: skip
    not_into_deposit_exit_code, not_into_deposit_output = await context.compose.run_operator_cli(
        "record-stray-payment-from-transaction",
        str(pol_sweeps[0]["transaction_hash"]),
        "--chain",
        FORK_CHAIN_KEY,
    )
    CHECKS.require(
        not_into_deposit_exit_code == 1 and "refused" in not_into_deposit_output,
        message=f"the sweep transaction recorded as stray: {not_into_deposit_output}",
    )
    cli_exit_code, cli_output = await context.compose.run_operator_cli(
        "record-stray-payment-from-transaction", late_transaction_hash, "--chain", FORK_CHAIN_KEY
    )
    CHECKS.require(
        cli_exit_code == 0 and closed_invoice_id in cli_output,
        message=f"record-stray-payment-from-transaction: {cli_output}",
    )
    closed_invoice = await context.api.wait_for_invoice(
        closed_invoice_id, description=f"final automatic refund of the recorded stray {NATIVE_SYMBOL}",
        condition=lambda current: find_final_stray_refund(current, asset_symbol=NATIVE_SYMBOL) is not None,
    )  # fmt: skip
    late_payer_net_wei = await context.chain.read_native_balance(late_payer.address) - late_payer_balance_before
    CHECKS.require(
        late_payer_net_wei == -late_gas_wei,
        message=f"the INC-001 payer is down {-late_payer_net_wei} wei, gas {late_gas_wei}",
    )
    repeat_exit_code, repeat_output = await context.compose.run_operator_cli(
        "record-stray-payment-from-transaction", late_transaction_hash, "--chain", FORK_CHAIN_KEY
    )
    CHECKS.require(
        repeat_exit_code == 1 and "already recorded" in repeat_output, message=f"recorded twice: {repeat_output}"
    )
    closed_invoice = await context.api.read_invoice(closed_invoice_id)
    CHECKS.require(len(closed_invoice["refunds"]) == 1 and closed_invoice["status"] == "expired"  # ty: ignore[invalid-argument-type]
          and closed_invoice["amount_received"] == "0", message=f"after the CLI: {closed_invoice}")  # fmt: skip

    # Someone else's address: the float refunds nothing; the seller settles with the payer.
    other_payer = PAYER_ACCOUNTS[7]
    other_note = "Browser e2e: USDC only, to someone else"
    other_invoice = await context.api.create_invoice(amount="25", currency="USD", asset_symbols=["USDC"],
                                   destination_address=context.accounts.create().address, note=other_note)  # fmt: skip
    other_invoice_id = str(other_invoice["id"])
    await context.chain.wait_for_receipt(
        await context.chain.send_transaction(sender=other_payer.address, to=str(other_invoice["deposit_address"]),
                         value_wei=stray_wei),
    )  # fmt: skip
    other_invoice = await wait_for_final_stray_payments(
        context, other_invoice_id, description="final stray payment on someone else's invoice"
    )
    other_handling = dict(other_invoice["stray_payments"][0])["refund_handling"]  # ty: ignore[not-subscriptable, no-matching-overload]
    CHECKS.require(other_handling == "receiver_settles", message=f"stray handling {other_handling}")
    await asyncio.sleep(5)  # a few watcher ticks: no refund may appear
    refused_reply = await context.http_client.post(
        f"{API_URL}/invoices/{other_invoice_id}/refunds",
        headers=context.api.account_headers,
        json={"to_address": other_payer.address, "amount": stray_amount_text},
    )
    CHECKS.require(refused_reply.status_code == 409 and refused_reply.json()["code"] == "refund_not_allowed",
          message=f"a refund on someone else's invoice answered {refused_reply.status_code} {refused_reply.text}")  # fmt: skip
    CHECKS.require(
        not (await context.api.read_invoice(other_invoice_id))["refunds"],
        message="a refund was recorded on someone else's invoice",
    )
    other_payer_page = run.watch_page(
        await (await run.open_payer_context(InjectedBrowserWallet(chain=context.chain, account=other_payer))).new_page()
    )
    await other_payer_page.goto(f"{PUBLIC_BASE_URL}/i/{other_invoice_id}")
    await expect(other_payer_page.get_by_test_id("invoice_stray_payment_line")).to_have_text(
        f"We got {stray_amount_text} {NATIVE_SYMBOL}. This link takes USDC only, so it wasn't counted. It goes to the seller, who "
        "can send it back.",
        timeout=30_000,
    )
    await run.take_screenshot(other_payer_page, moment="payer_wrong_coin_receiver_settles")
    await other_payer_page.context.close()
    settle_page = await run.open_phone_page(signed_in=True)
    await settle_page.goto(f"{PUBLIC_BASE_URL}/activity")
    await settle_page.locator("#invoice_list button", has_text=other_note).first.click()
    other_overlay = settle_page.get_by_test_id("invoice_actions_overlay")
    await expect(other_overlay.get_by_test_id("stray_refund_handling_line")).to_have_text(
        "It went to the receiver with the rest. Settle it with the payer.", timeout=30_000
    )
    await settle_page.wait_for_timeout(600)
    await run.take_screenshot(settle_page, moment="account_wrong_coin_receiver_settles")
    await settle_page.context.close()
    run.check_no_page_errors()
    return {"invoice_id": invoice_id, "stray_transaction": stray_transaction_hash,
            "seconds_until_alert": seconds_until_shown, "stray_refund": stray_refund, "pol_sweeps": pol_sweeps,
            "account_events": account_event_types, "inc_001_replay_invoice_id": closed_invoice_id,
            "inc_001_replay_refunds": closed_invoice["refunds"], "other_invoice_id": other_invoice_id,
            "other_refund_reply": refused_reply.json(), "screenshots": run.screenshot_paths}  # fmt: skip


async def pause_watcher(context: ForkStack) -> None:
    """Freeze the watcher (`docker compose pause`) so the invoice stays as it is while the chain moves on."""
    await context.compose.run("pause", "watcher")  # fmt: skip


async def unpause_watcher(context: ForkStack) -> None:
    await context.compose.run("unpause", "watcher")  # fmt: skip


async def check_transaction_hash_in_sheet(
    payer_page: Page, *, transaction_hash_text: str, expected: re.Pattern[str]
) -> str:
    """Type a hash into the open "I've paid" sheet, check it, and match the one sentence it answers."""
    await PAGES.check_open_sheets_fit_the_screen(payer_page, what='the "I\'ve paid" sheet')
    await payer_page.locator("#transaction_hash_input").fill(transaction_hash_text)
    await payer_page.click("#check_transaction_hash_button")
    check_message = payer_page.get_by_test_id("payment_check_message")
    await expect(check_message).to_have_text(expected, timeout=60_000)
    return await check_message.inner_text()


async def take_layout_shots(run: BrowserScenarioRun, payer_page: Page, *, moment: str) -> None:
    """The screen at 360 and 430 px besides the default 390: no sideways scroll."""
    for width, height in ((360, 740), (430, 932)):
        await payer_page.set_viewport_size({"width": width, "height": height})
        await payer_page.wait_for_timeout(300)
        CHECKS.require(not await PAGES.scrolls_sideways(payer_page), message=f"{moment} scrolls sideways at {width} px")
        await run.take_screenshot(payer_page, moment=f"{moment}_{width}px")
    await payer_page.set_viewport_size(PAYER_PHONE_VIEWPORT)


async def scenario_i_paid_checks_the_chain(context: ForkStack, *, browser: Browser) -> dict[str, object]:
    """7. "I've paid": the deposit reread after a right-coin send, then every transaction-hash case on a USDC-only
    invoice, the wrong-coin hash recorded and sent back by itself. The watcher is paused while the page is read, so
    nothing but the check can explain what the page says."""
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="i_paid")
    payer_account = PAYER_ACCOUNTS[9]
    chain_name = FORK_CHAIN_NAME
    messages: dict[str, str] = {}

    # A right-coin send, then "I've paid": the reread finds it before the watcher does.
    pol_invoice = await context.api.create_invoice(amount="2", currency="USD", asset_symbols=[NATIVE_SYMBOL],
                                 destination_address=context.accounts.create().address, note=f"Browser e2e: I paid, {NATIVE_SYMBOL}")  # fmt: skip
    pol_invoice_id = str(pol_invoice["id"])
    wallet = InjectedBrowserWallet(chain=context.chain, account=payer_account)
    payer_page = run.watch_page(await (await run.open_payer_context(wallet)).new_page())
    await payer_page.goto(f"{PUBLIC_BASE_URL}/i/{pol_invoice_id}")
    await PAGES.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
    await PAGES.expect_pay_with_coin_button_text(payer_page, asset_symbol=NATIVE_SYMBOL, chain_name=chain_name)
    await run.take_screenshot(payer_page, moment="payer_confirm_pol")
    await confirm_coin_and_network(payer_page, asset_symbol=NATIVE_SYMBOL)
    await run.take_screenshot(payer_page, moment="payer_send_screen_with_i_paid")
    await pause_watcher(context)
    try:
        payment_hash = await context.chain.send_transaction(
            sender=payer_account.address, to=str(pol_invoice["deposit_address"]),
            value_wei=context.chain.to_base_units(str(pol_invoice["amount_due"]), decimals=18),
        )  # fmt: skip
        await context.chain.wait_for_receipt(payment_hash)
        await payer_page.click("#i_paid_button")
        check_message = payer_page.get_by_test_id("payment_check_message")
        await expect(check_message).to_have_text(
            re.compile(
                rf"^Found it: [\d,.]+ {NATIVE_SYMBOL} (is on its way\. It counts as soon as .+|arrived and is counted\.)$"
            ),
            timeout=30_000,
        )
        messages["right_coin_reread"] = await check_message.inner_text()
        await run.take_screenshot(payer_page, moment="payer_i_paid_found")
        # It closes by itself once said.
        await expect(payer_page.get_by_test_id("payment_check_sheet")).to_have_count(0, timeout=10_000)
    finally:
        await unpause_watcher(context)
    await PAGES.wait_for_status(payer_page, title="Paid")
    await payer_page.context.close()

    # A USDC-only invoice to the operator's address: wrong-coin money there goes back by itself.
    usdc_invoice = await context.api.create_invoice(amount="25", currency="USD", asset_symbols=["USDC"],
                                  destination_address=context.operator_destination_address,
                                  note="Browser e2e: I paid, USDC only")  # fmt: skip
    usdc_invoice_id = str(usdc_invoice["id"])
    deposit_address = str(usdc_invoice["deposit_address"])
    wallet = InjectedBrowserWallet(chain=context.chain, account=payer_account)
    payer_page = run.watch_page(await (await run.open_payer_context(wallet)).new_page())
    await payer_page.goto(f"{PUBLIC_BASE_URL}/i/{usdc_invoice_id}")
    await PAGES.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
    await take_layout_shots(run, payer_page, moment="payer_confirm_usdc")
    await confirm_coin_and_network(payer_page, asset_symbol="USDC")
    await take_layout_shots(run, payer_page, moment="payer_send_screen")
    stray_wei = 30 * NATIVE_UNIT_WEI
    await pause_watcher(context)
    try:
        wrong_coin_hash = await context.chain.send_transaction(sender=payer_account.address, to=deposit_address,
                                           value_wei=stray_wei)  # fmt: skip
        await context.chain.wait_for_receipt(wrong_coin_hash)
        other_address_hash = await context.chain.send_transaction(sender=payer_account.address,
                                              to=context.accounts.create().address, value_wei=NATIVE_UNIT_WEI)  # fmt: skip
        await context.chain.wait_for_receipt(other_address_hash)
        # Past `finalized` (2 blocks behind on this fork): final, and unseen by the paused watcher.
        await context.chain.call("anvil_mine", hex(4))
        await payer_page.click("#i_paid_button")
        await expect(payer_page.get_by_test_id("payment_check_message")).to_have_text(
            f"Nothing for this invoice on {chain_name} yet.", timeout=30_000
        )
        await expect(payer_page.locator("#transaction_hash_input")).to_be_visible()
        await run.take_screenshot(payer_page, moment="payer_i_paid_asks_for_hash")
        await take_layout_shots(run, payer_page, moment="payer_i_paid_sheet")
        messages["tron_style_hash"] = await check_transaction_hash_in_sheet(
            payer_page, transaction_hash_text=wrong_coin_hash.removeprefix("0x"),
            expected=re.compile(rf"^That doesn't look like a {re.escape(chain_name)} transaction\."),
        )  # fmt: skip
        await run.take_screenshot(payer_page, moment="payer_i_paid_not_a_polygon_hash")
        messages["random_hash"] = await check_transaction_hash_in_sheet(
            payer_page, transaction_hash_text="0x" + "5c" * 32,
            expected=re.compile(rf"^There's no transaction with that hash on {re.escape(chain_name)}\. If you sent on "
                                r"another network, the money doesn't arrive here: contact the seller\.$"),
        )  # fmt: skip
        await run.take_screenshot(payer_page, moment="payer_i_paid_not_on_chain")
        messages["other_address_hash"] = await check_transaction_hash_in_sheet(
            payer_page, transaction_hash_text=other_address_hash,
            expected=re.compile(r"^That transaction didn't send money to this invoice's address\."),
        )  # fmt: skip
        await run.take_screenshot(payer_page, moment="payer_i_paid_other_address")
        messages["wrong_coin_hash"] = await check_transaction_hash_in_sheet(
            payer_page, transaction_hash_text=wrong_coin_hash,
            expected=re.compile(rf"^We got 30\.00 {NATIVE_SYMBOL}\. This link takes USDC only, so it's being sent back to the "
                                r"address it came from\.$"),
        )  # fmt: skip
        await run.take_screenshot(payer_page, moment="payer_i_paid_wrong_coin_recorded")
        recorded = await context.api.read_public_invoice(usdc_invoice_id)
        stray_payments = list(recorded["stray_payments"])  # ty: ignore[invalid-argument-type]
        CHECKS.require(len(stray_payments) == 1, message=f"stray payments after the hash: {stray_payments}")
        stray_payment = dict(stray_payments[0])  # ty: ignore[no-matching-overload]
        CHECKS.require(stray_payment["transaction_hash"] == wrong_coin_hash and stray_payment["from_address"] == payer_account.address
              and stray_payment["asset_symbol"] == NATIVE_SYMBOL and stray_payment["is_final"] is True
              and stray_payment["refund_handling"] == "automatic", message=f"stray payment {stray_payment}")  # fmt: skip
        CHECKS.require(recorded["status"] == "awaiting_payment" and recorded["amount_received"] == "0",
              message=f"the hash check credited the invoice: {recorded['status']} {recorded['amount_received']}")  # fmt: skip
        # The same hash again records nothing more.
        repeat_reply = await context.http_client.post(f"{API_URL}/public/invoices/{usdc_invoice_id}/payment-checks",
                                                json={"transaction_hash": wrong_coin_hash})  # fmt: skip
        CHECKS.require(repeat_reply.status_code == 200 and repeat_reply.json()["outcome"] == "wrong_coin_recorded"
              and len(repeat_reply.json()["invoice"]["stray_payments"]) == 1,
              message=f"the repeat check answered {repeat_reply.status_code} {repeat_reply.text[:300]}")  # fmt: skip
        await payer_page.click("#close_payment_check_button")
        await expect(payer_page.get_by_test_id("payment_check_sheet")).to_have_count(0)
        payer_balance_before_refund = await context.chain.read_native_balance(payer_account.address)
    finally:
        await unpause_watcher(context)

    # Once the watcher runs again, the recorded POL goes back by itself, once.
    refunded_invoice = await context.api.wait_for_invoice(
        usdc_invoice_id, description=f"final automatic refund of the {NATIVE_SYMBOL} the hash check recorded",
        condition=lambda current: find_final_stray_refund(current, asset_symbol=NATIVE_SYMBOL) is not None,
    )  # fmt: skip
    pol_refunds = [refund for refund in refunded_invoice["refunds"] if refund["asset_symbol"] == NATIVE_SYMBOL]  # ty: ignore[not-iterable]
    CHECKS.require(len(pol_refunds) == 1 and pol_refunds[0]["amount"] == "30"
          and pol_refunds[0]["to_address"] == payer_account.address, message=f"{NATIVE_SYMBOL} refunds {pol_refunds}")  # fmt: skip
    refunded_wei = await context.chain.read_native_balance(payer_account.address) - payer_balance_before_refund
    CHECKS.require(refunded_wei == stray_wei, message=f"the payer got {refunded_wei} wei back, sent {stray_wei}")
    await expect(payer_page.get_by_test_id("invoice_stray_payment_line")).to_have_text(
        f"We got 30.00 {NATIVE_SYMBOL}. This link takes USDC only, so it was sent back to the address it came from.",
        timeout=60_000,
    )
    await expect(payer_page.get_by_test_id("invoice_refund_row")).to_contain_text("30.00")
    await run.take_screenshot(payer_page, moment="payer_i_paid_wrong_coin_sent_back")
    await payer_page.context.close()

    # Desktop (the sheet is a Dialog there), then the confirm screen in dark.
    desktop_context = await browser.new_context(
        viewport=ACCOUNT_DESKTOP_VIEWPORT,
        locale=BROWSER_LOCALE,
        reduced_motion="reduce",
    )
    desktop_page = run.watch_page(await desktop_context.new_page())
    await desktop_page.goto(f"{PUBLIC_BASE_URL}/i/{usdc_invoice_id}")
    await PAGES.wait_for_status(desktop_page, title="Awaiting payment", timeout_milliseconds=30_000)
    await run.take_screenshot(desktop_page, moment="desktop_confirm_usdc")
    await confirm_coin_and_network(desktop_page, asset_symbol="USDC")
    await desktop_page.click("#i_paid_button")
    await expect(desktop_page.get_by_role("dialog")).to_be_visible()
    await expect(desktop_page.get_by_test_id("payment_check_message")).to_contain_text(
        f"We got 30.00 {NATIVE_SYMBOL}", timeout=30_000
    )
    await run.take_screenshot(desktop_page, moment="desktop_i_paid_dialog")
    await desktop_context.close()
    dark_page = await run.open_phone_page(color_scheme="dark")
    await dark_page.goto(f"{PUBLIC_BASE_URL}/i/{usdc_invoice_id}")
    await PAGES.wait_for_status(dark_page, title="Awaiting payment", timeout_milliseconds=30_000)
    await run.take_screenshot(dark_page, moment="payer_confirm_usdc_dark")
    await dark_page.context.close()
    run.check_no_page_errors()
    return {"pol_invoice_id": pol_invoice_id, "usdc_invoice_id": usdc_invoice_id, "payment_tx": payment_hash,
            "wrong_coin_tx": wrong_coin_hash, "other_address_tx": other_address_hash, "messages": messages,
            "pol_refunds": pol_refunds, "screenshots": run.screenshot_paths}  # fmt: skip


async def hide_and_show_page(payer_page: Page) -> None:
    """What a trip to the wallet app does to the page: `visibilitychange` to hidden, then back to visible. Headless
    Chromium never hides a page by itself, so `document.visibilityState` is overridden around each event."""
    await payer_page.evaluate("""() => {
      for (const visibilityState of ["hidden", "visible"]) {
        Object.defineProperty(document, "visibilityState", { configurable: true, get: () => visibilityState })
        document.dispatchEvent(new Event("visibilitychange"))
      }
      delete document.visibilityState
    }""")


async def wait_for_receipt_status(chain: ForkChainClient, transaction_hash: str) -> str:
    """The mined receipt's status ("0x1" or "0x0"); `wait_for_receipt` refuses a revert, which is the point here."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        receipt = await chain.call("eth_getTransactionReceipt", transaction_hash)
        if isinstance(receipt, dict):
            return str(receipt["status"])
        await asyncio.sleep(0.5)
    raise AssertionError(f"transaction {transaction_hash} was not mined in 30 s")


async def create_invoice_within_write_budget(context: ForkStack, **fields: object) -> dict[str, object]:
    """`create_invoice`, waiting out the API's 10 writes a minute per IP (GCRA: one more every 6 s), which the scenario
    before and this one's own page checks spend."""
    for _ in range(15):
        try:
            return await context.api.create_invoice(**fields)
        except AssertionError as error:
            if "rate_limited" not in str(error):
                raise
            await asyncio.sleep(6)
    return await context.api.create_invoice(**fields)


async def pay_with_wallet_and_wait_for_lock(payer_page: Page, wallet: InjectedBrowserWallet) -> str:
    """Tap "Pay with wallet" and wait for the hash and the lock; the one transaction's hash."""
    await payer_page.click("#pay_with_wallet_button")
    await expect(payer_page.get_by_test_id("invoice_wallet_message")).to_contain_text(
        "Sent. This page updates by itself", timeout=30_000
    )
    await expect(payer_page.locator("#pay_with_wallet_button")).to_have_text("Waiting for confirmation…")
    CHECKS.require(len(wallet.sent_transaction_hashes) == 1, message=f"wallet sent {wallet.sent_transaction_hashes}")
    return wallet.sent_transaction_hashes[0]


async def scenario_send_lock_survives_a_reload(context: ForkStack, *, browser: Browser) -> dict[str, object]:
    """8. The wallet send's lock is kept per invoice in the tab's sessionStorage: a reload before the invoice moves
    locks the page again and asks the chain about that hash. The watcher is paused for the on-its-way case, so only
    the stored hash can explain the lock."""
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="send_lock")
    chain_name = FORK_CHAIN_NAME
    messages: dict[str, str] = {}

    # The manual path has no hash to lock on: after a copy and a trip away, "I've paid" is pointed at.
    payer_account = PAYER_ACCOUNTS[10]
    pol_invoice = await create_invoice_within_write_budget(
        context, amount="2", currency="USD", asset_symbols=[NATIVE_SYMBOL], destination_address=context.accounts.create().address,
        note="Browser e2e: send lock",
    )  # fmt: skip
    pol_invoice_id = str(pol_invoice["id"])
    wallet = InjectedBrowserWallet(chain=context.chain, account=payer_account)
    payer_page = run.watch_page(await (await run.open_payer_context(wallet)).new_page())
    await payer_page.goto(f"{PUBLIC_BASE_URL}/i/{pol_invoice_id}")
    await PAGES.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
    await confirm_coin_and_network(payer_page, asset_symbol=NATIVE_SYMBOL)
    nudge_line = payer_page.get_by_test_id("payment_check_nudge")
    await hide_and_show_page(payer_page)
    CHECKS.require(await nudge_line.count() == 0, message="the nudge showed without a copy or a wallet hand-off")
    await payer_page.get_by_test_id("invoice_address_copy").click()
    await hide_and_show_page(payer_page)
    await expect(nudge_line).to_have_text("Sent it? Tap “I've paid” and we'll look for it.")
    CHECKS.require(
        await payer_page.locator("#i_paid_button").count() == 1, message="the nudge added a second I've paid"
    )
    await run.take_screenshot(payer_page, moment="payer_i_paid_nudge")
    await take_layout_shots(run, payer_page, moment="payer_i_paid_nudge")

    pay_button = payer_page.locator("#pay_with_wallet_button")
    wallet_message = payer_page.get_by_test_id("invoice_wallet_message")
    await pause_watcher(context)
    try:
        payment_hash = await pay_with_wallet_and_wait_for_lock(payer_page, wallet)
        await context.chain.wait_for_receipt(payment_hash)
        await payer_page.reload()
        await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)
        await expect(pay_button).to_have_text("Waiting for confirmation…")
        await expect(pay_button).to_be_disabled()
        await expect(wallet_message).to_have_text(
            re.compile(rf"^Your payment is on its way\. This page updates by itself once {re.escape(chain_name)} "
                       r"confirms it\."), timeout=STORED_SEND_CHECK_TIMEOUT_MILLISECONDS,
        )  # fmt: skip
        messages["on_its_way"] = await wallet_message.inner_text()
        await expect(payer_page.get_by_test_id("invoice_qr_lock_overlay")).to_be_visible()
        CHECKS.require(await nudge_line.count() == 0, message="the nudge shows while the wallet send is locked")
        unseen = await context.api.read_public_invoice(pol_invoice_id)
        CHECKS.require(unseen["status"] == "awaiting_payment" and not unseen["payments"],
              message=f"the paused watcher counted it already: {unseen['status']} {unseen['payments']}")  # fmt: skip
        await run.take_screenshot(payer_page, moment="payer_reloaded_still_locked")
        await take_layout_shots(run, payer_page, moment="payer_reloaded_still_locked")
        # A second reload still holds: the page never offers a live "Pay with wallet" while the money is on its way.
        await payer_page.reload()
        await expect(wallet_message).to_contain_text(
            "Your payment is on its way", timeout=STORED_SEND_CHECK_TIMEOUT_MILLISECONDS
        )
        await expect(pay_button).to_be_disabled()
    finally:
        await unpause_watcher(context)
    await PAGES.wait_for_status(payer_page, title="Paid")
    paid_invoice = await context.api.read_public_invoice(pol_invoice_id)
    CHECKS.require(
        len(wallet.sent_transaction_hashes) == 1, message=f"the wallet sent {wallet.sent_transaction_hashes}"
    )
    CHECKS.require(paid_invoice["status"] == "paid" and len(list(paid_invoice["payments"])) == 1,  # ty: ignore[invalid-argument-type]
          message=f"paid once? {paid_invoice['status']}, payments {paid_invoice['payments']}")  # fmt: skip
    await payer_page.context.close()

    # A wallet send that reverted on chain: a reload clears the lock and says no money moved.
    failing_payer = PAYER_ACCOUNTS[11]  # POL for gas, no USDC
    usdc_invoice = await create_invoice_within_write_budget(
        context, amount="1", currency="USD", asset_symbols=["USDC"], destination_address=context.accounts.create().address,
        note="Browser e2e: send lock, reverted",
    )  # fmt: skip
    usdc_invoice_id = str(usdc_invoice["id"])
    wallet = InjectedBrowserWallet(chain=context.chain, account=failing_payer, fixed_gas=120_000)
    payer_page = run.watch_page(await (await run.open_payer_context(wallet)).new_page())
    await payer_page.goto(f"{PUBLIC_BASE_URL}/i/{usdc_invoice_id}")
    await PAGES.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
    await confirm_coin_and_network(payer_page, asset_symbol="USDC")
    reverted_hash = await pay_with_wallet_and_wait_for_lock(payer_page, wallet)
    reverted_status = await wait_for_receipt_status(context.chain, reverted_hash)
    CHECKS.require(reverted_status == "0x0", message=f"the uncovered USDC transfer mined with status {reverted_status}")
    await payer_page.reload()
    wallet_message = payer_page.get_by_test_id("invoice_wallet_message")
    await expect(wallet_message).to_have_text(
        f"Your last payment failed on {chain_name}, so no money moved. You can send it again.",
        timeout=STORED_SEND_CHECK_TIMEOUT_MILLISECONDS,
    )
    messages["failed"] = await wallet_message.inner_text()
    pay_button = payer_page.locator("#pay_with_wallet_button")
    await expect(pay_button).to_have_text("Pay with wallet")
    await expect(pay_button).to_be_enabled()
    CHECKS.require(
        await payer_page.get_by_test_id("invoice_qr_lock_overlay").count() == 0,
        message="the QR stays dimmed after a failed send",
    )
    await run.take_screenshot(payer_page, moment="payer_reloaded_failed_send")
    await payer_page.context.close()

    # A wallet send that went to another address: a reload clears the lock with one plain line.
    other_invoice = await create_invoice_within_write_budget(
        context, amount="1", currency="USD", asset_symbols=[NATIVE_SYMBOL], destination_address=context.accounts.create().address,
        note="Browser e2e: send lock, elsewhere",
    )  # fmt: skip
    other_invoice_id = str(other_invoice["id"])
    wallet = InjectedBrowserWallet(chain=context.chain, account=failing_payer,
                                   redirect_native_sends_to=context.accounts.create().address)  # fmt: skip
    payer_page = run.watch_page(await (await run.open_payer_context(wallet)).new_page())
    await payer_page.goto(f"{PUBLIC_BASE_URL}/i/{other_invoice_id}")
    await PAGES.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
    await confirm_coin_and_network(payer_page, asset_symbol=NATIVE_SYMBOL)
    elsewhere_hash = await pay_with_wallet_and_wait_for_lock(payer_page, wallet)
    await context.chain.wait_for_receipt(elsewhere_hash)
    await payer_page.reload()
    wallet_message = payer_page.get_by_test_id("invoice_wallet_message")
    await expect(wallet_message).to_have_text(
        "Your last send didn't go to this invoice's address, so it wasn't counted.",
        timeout=STORED_SEND_CHECK_TIMEOUT_MILLISECONDS,
    )
    messages["other_address"] = await wallet_message.inner_text()
    pay_button = payer_page.locator("#pay_with_wallet_button")
    await expect(pay_button).to_have_text("Pay with wallet")
    await expect(pay_button).to_be_enabled()
    await run.take_screenshot(payer_page, moment="payer_reloaded_other_address")
    CHECKS.require(
        not await PAGES.scrolls_sideways(payer_page), message="the other-address line scrolls sideways at 390 px"
    )
    await payer_page.context.close()
    # The scenarios before spend the 10-a-minute write budget, so a reload's check can get a 429; the page asks again
    # after Retry-After (the lines above prove it got its answer), but Chromium still logs the refused fetch.
    run.page_errors = [error for error in run.page_errors if "status of 429 (Too Many Requests)" not in error]
    run.check_no_page_errors()
    return {"pol_invoice_id": pol_invoice_id, "payment_tx": payment_hash, "usdc_invoice_id": usdc_invoice_id,
            "reverted_tx": reverted_hash, "other_invoice_id": other_invoice_id, "elsewhere_tx": elsewhere_hash,
            "messages": messages, "screenshots": run.screenshot_paths}  # fmt: skip


# ---- Settings: per-network defaults and sheet widths (scenario 10) ----

# A 375 px iPhone (SE 3rd gen, 12 mini): the narrowest phone the pages are built for. In Chromium: Playwright's WebKit
# does not send a Secure cookie to http://localhost, so it cannot be signed in on the stack.
NARROW_PHONE_VIEWPORT = {"width": 375, "height": 667}
SETTINGS_GROUP_HEADINGS = ["Getting paid", "Payer page", "Security", "Connect", "Records"]
SETTINGS_SHEET_ROW_IDS = [
    "settings_payout_address_row", "settings_accepted_coins_row", "settings_support_contact_row",
    "settings_passkeys_row", "settings_discord_row", "settings_webhook_row", "settings_api_tokens_row",
    "settings_invoice_export_row",
]  # fmt: skip
CHAIN_LIFETIME_MINUTES = 45
CHAIN_ACCURACY_PERCENT = "2.5"


async def open_narrow_phone_page(run: BrowserScenarioRun) -> Page:
    """A signed-in 375 px phone page: mobile viewport, touch, no motion."""
    phone_context = await run.browser.new_context(
        viewport=NARROW_PHONE_VIEWPORT,  # ty: ignore[invalid-argument-type]
        locale=BROWSER_LOCALE,
        device_scale_factor=2,
        is_mobile=True,
        has_touch=True,
        reduced_motion="reduce",
    )
    await phone_context.add_cookies([{
        "name": ACCOUNT_SESSION_COOKIE_NAME, "value": run.stack.account_session_token,
        "domain": PUBLIC_BASE_HOST, "path": "/", "secure": True, "httpOnly": True, "sameSite": "Strict",
    }])  # fmt: skip
    return run.watch_page(await phone_context.new_page())


async def read_account_session(context: ForkStack) -> dict[str, object]:
    reply = await context.http_client.get(f"{API_URL}/sessions/current", headers=context.api.account_headers)
    reply.raise_for_status()
    return reply.json()


def read_saved_terms(session: dict[str, object]) -> dict[str, tuple[int | None, str | None]]:
    """Every enabled network's saved (invoice lifetime in seconds, shortfall in percent); None where nothing is."""
    return {
        chain_key: (chain_settings["invoice_lifetime_seconds"], chain_settings["underpayment_tolerance_percent"])
        for chain_key, chain_settings in dict(session["chain_settings"]).items()  # ty: ignore[no-matching-overload]
    }


async def save_account_settings_through_api(context: ForkStack, **fields: object) -> dict[str, object]:
    reply = await context.http_client.patch(f"{API_URL}/account", json=fields, headers=context.api.account_headers)
    CHECKS.require(
        reply.status_code == 200, message=f"PATCH /account {fields} answered {reply.status_code} {reply.text}"
    )
    return reply.json()


def read_invoice_window_seconds(invoice: dict[str, object]) -> float:
    created_at = datetime.fromisoformat(str(invoice["created_at"]))
    return (datetime.fromisoformat(str(invoice["expires_at"])) - created_at).total_seconds()


def check_invoice_takes_chain_defaults(invoice: dict[str, object], *, what: str) -> None:
    window_seconds = read_invoice_window_seconds(invoice)
    CHECKS.require(invoice["underpayment_tolerance_percent"] == CHAIN_ACCURACY_PERCENT
          and abs(window_seconds - CHAIN_LIFETIME_MINUTES * 60) < 5,
          message=f"{what}: {invoice['underpayment_tolerance_percent']}% and {window_seconds} s, wanted the network's "
          f"{CHAIN_ACCURACY_PERCENT}% and {CHAIN_LIFETIME_MINUTES} min")  # fmt: skip


async def check_settings_sheets_fit(run: BrowserScenarioRun, page: Page) -> None:
    """/settings' groups in order, and every row's sheet within the 375 px screen."""
    await page.goto(f"{PUBLIC_BASE_URL}/settings")
    await expect(page.locator("#settings_accepted_coins_row")).to_be_visible(timeout=30_000)
    headings = [heading.strip() for heading in await page.locator("h2").all_inner_texts()]
    CHECKS.require(headings == SETTINGS_GROUP_HEADINGS, message=f"/settings groups read {headings}")
    CHECKS.require(not await PAGES.scrolls_sideways(page), message="/settings scrolls sideways at 375 px")
    await run.take_screenshot(page, moment="settings")
    for row_id in SETTINGS_SHEET_ROW_IDS:
        await page.click(f"#{row_id}")
        await expect(page.get_by_role("dialog").first).to_be_visible()
        if row_id == "settings_invoice_export_row":
            await page.fill("#settings_invoice_export_from_input", "2026-10-01")
            await page.fill("#settings_invoice_export_to_input", "2026-10-22")
        await PAGES.check_open_sheets_fit_the_screen(page, what=f"{row_id}'s sheet")
        await run.take_screenshot(page, moment=f"{row_id}_sheet")
        await page.keyboard.press("Escape")
        await expect(page.get_by_role("dialog")).to_have_count(0)


async def save_chain_defaults_in_coins_sheet(run: BrowserScenarioRun, page: Page) -> None:
    """The Coins sheet's section for the fork's network: a wrong window refused under its field, then this network's
    time to pay and shortfall saved, and shown again after a reload."""
    await page.click("#settings_accepted_coins_row")
    await expect(page.locator(f"#settings_chain_section_{FORK_CHAIN_KEY}")).to_be_visible()
    await expect(page.locator(f"#settings_finality_note_{FORK_CHAIN_KEY}")).to_contain_text("finalized")
    CHECKS.require(await page.locator(f"#settings_confirmations_input_{FORK_CHAIN_KEY}").count() == 0,
          message="an EVM network offers a confirmation count")  # fmt: skip
    lifetime_input = page.locator(f"#settings_lifetime_minutes_input_{FORK_CHAIN_KEY}")
    await lifetime_input.fill("3")
    await expect(page.locator(f"#settings_lifetime_minutes_error_{FORK_CHAIN_KEY}")).to_be_visible()
    await expect(page.locator("#settings_save_accepted_coins_button")).to_be_disabled()
    await lifetime_input.fill(str(CHAIN_LIFETIME_MINUTES))
    # Typed with a decimal comma, as a comma locale writes it: read as 2.5, never as an empty field's default.
    await page.locator(f"#settings_underpayment_tolerance_percent_input_{FORK_CHAIN_KEY}").fill(
        CHAIN_ACCURACY_PERCENT.replace(".", ",")
    )
    await PAGES.check_open_sheets_fit_the_screen(page, what="the filled Coins sheet")
    await run.take_screenshot(page, moment="coins_sheet_filled")
    await page.click("#settings_save_accepted_coins_button")
    await expect(page.get_by_role("dialog")).to_have_count(0)
    session = await read_account_session(run.stack)
    CHECKS.require(read_saved_terms(session) == {FORK_CHAIN_KEY: (CHAIN_LIFETIME_MINUTES * 60, CHAIN_ACCURACY_PERCENT)},
          message=f"the session after Save: {session}")  # fmt: skip
    await page.reload()
    await page.click("#settings_accepted_coins_row")
    await expect(page.locator(f"#settings_lifetime_minutes_input_{FORK_CHAIN_KEY}")).to_have_value(
        str(CHAIN_LIFETIME_MINUTES)
    )
    await page.keyboard.press("Escape")
    await expect(page.get_by_role("dialog")).to_have_count(0)


async def create_invoice_on_narrow_front_page(page: Page) -> str:
    """/ at 375 px with Options left empty ("Network default"), its sheets within the screen; returns the invoice id."""
    await page.goto(f"{PUBLIC_BASE_URL}/")
    await expect(page.locator("#create_button")).to_be_enabled(timeout=30_000)
    await page.click("#invoice_options_button")
    await expect(page.locator("#lifetime_minutes_input")).to_have_attribute("placeholder", "Network default")
    await PAGES.check_open_sheets_fit_the_screen(page, what="the options sheet on /")
    await page.click("#invoice_options_done_button")
    await expect(page.get_by_role("dialog")).to_have_count(0)
    await page.click("#accepted_coins_button")
    await expect(page.locator('[data-testid^="accepted_coin_toggle_"]').first).to_be_visible()
    await PAGES.check_open_sheets_fit_the_screen(page, what="the coins sheet on /")
    await page.keyboard.press("Escape")
    await expect(page.get_by_role("dialog")).to_have_count(0)
    await page.fill("#amount_input", "2")
    await page.click("#create_button")
    await page.wait_for_url(re.compile(r"/i/inv_"), timeout=30_000)
    await expect(page.get_by_test_id("creator_share_overlay")).to_be_visible()
    await PAGES.check_open_sheets_fit_the_screen(page, what="the share Drawer")
    return PAGES.read_invoice_id(page.url)


async def check_link_payer_invoice_takes_chain_defaults(context: ForkStack) -> str:
    """A quantity link made without terms reads null and gives its payer's invoice the network's; returns its id."""
    link_reply = await context.http_client.post(
        f"{API_URL}/payment-links", headers=context.api.account_headers,
        json={"price": {"amount": "2", "currency": "USD"}, "accepted_assets": {FORK_CHAIN_KEY: ["USDC"]}, "quantity": 1,
              "note": "Browser e2e: chain default link"},
    )  # fmt: skip
    CHECKS.require(link_reply.status_code == 201, message=f"link: {link_reply.status_code} {link_reply.text}")
    payment_link = link_reply.json()
    CHECKS.require(payment_link["lifetime_seconds"] is None and payment_link["underpayment_tolerance_percent"] is None,
          message=f"a link made without terms reads {payment_link['lifetime_seconds']}, "
          f"{payment_link['underpayment_tolerance_percent']}")  # fmt: skip
    slot_reply = await context.http_client.post(
        f"{API_URL}/public/payment-links/{payment_link['id']}/invoices",
        json={"asset_symbol": "USDC", "chain_id": FORK_CHAIN_KEY},
    )
    CHECKS.require(slot_reply.status_code == 201, message=f"slot: {slot_reply.status_code} {slot_reply.text}")
    link_invoice = await context.api.read_invoice(str(slot_reply.json()["id"]))
    check_invoice_takes_chain_defaults(link_invoice, what="the link payer's invoice")
    close_reply = await context.http_client.post(
        f"{API_URL}/payment-links/{payment_link['id']}/close", headers=context.api.account_headers
    )
    close_reply.raise_for_status()
    return str(link_invoice["id"])


async def check_chain_default_refusals(context: ForkStack) -> None:
    """An unknown network and a shortfall out of bounds are refused."""
    unknown_reply = await context.http_client.patch(
        f"{API_URL}/account", json={"chain_settings": {"no_such_chain": {"invoice_lifetime_seconds": 600}}},
        headers=context.api.account_headers,
    )  # fmt: skip
    CHECKS.require(unknown_reply.status_code == 400 and unknown_reply.json()["code"] == "chain_not_enabled",
          message=f"an unknown network answered {unknown_reply.status_code} {unknown_reply.text}")  # fmt: skip
    bounds_reply = await context.http_client.patch(
        f"{API_URL}/account", json={"chain_settings": {FORK_CHAIN_KEY: {"underpayment_tolerance_percent": "5.01"}}},
        headers=context.api.account_headers,
    )  # fmt: skip
    CHECKS.require(
        bounds_reply.status_code in {400, 422}, message=f"5.01% answered {bounds_reply.status_code} {bounds_reply.text}"
    )


async def scenario_settings_per_chain_defaults_and_sheet_widths(
    context: ForkStack,
    *,
    browser: Browser,
) -> dict[str, object]:
    """/settings at 375 px: the groups in order, every row's sheet within the screen; the Coins sheet's per-network
    time to pay and shortfall saved and taken by an invoice made on / with Options left empty, an account invoice and
    a quantity link's payer invoice made without them over the API, but not by an invoice that names its own; an
    unknown network and an out-of-bounds shortfall refused; everything cleared again at the end."""
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="settings_widths")
    page = await open_narrow_phone_page(run)
    try:
        await check_settings_sheets_fit(run, page)
        await save_chain_defaults_in_coins_sheet(run, page)
        form_invoice = await context.api.read_invoice(await create_invoice_on_narrow_front_page(page))
        check_invoice_takes_chain_defaults(form_invoice, what="/'s invoice with Options left empty")
        defaulted_invoice = await create_invoice_within_write_budget(
            context, amount="2", currency="USD", asset_symbols=["USDC"]
        )
        check_invoice_takes_chain_defaults(defaulted_invoice, what="an API invoice without terms")
        explicit_invoice = await create_invoice_within_write_budget(
            context,
            amount="2",
            currency="USD",
            asset_symbols=["USDC"],
            lifetime_seconds=600,
            underpayment_tolerance_percent="0.5",
        )
        CHECKS.require(explicit_invoice["underpayment_tolerance_percent"] == "0.5"
              and abs(read_invoice_window_seconds(explicit_invoice) - 600) < 5,
              message=f"an API invoice with its own terms: {explicit_invoice}")  # fmt: skip
        link_invoice_id = await check_link_payer_invoice_takes_chain_defaults(context)
        await check_chain_default_refusals(context)
        run.check_no_page_errors()
        return {"form_invoice_id": form_invoice["id"], "defaulted_invoice_id": defaulted_invoice["id"],
                "explicit_invoice_id": explicit_invoice["id"], "link_invoice_id": link_invoice_id,
                "screenshots": run.screenshot_paths}  # fmt: skip
    finally:
        # Every later scenario expects the server's 30 minutes and 1%.
        cleared = await save_account_settings_through_api(
            context,
            chain_settings={FORK_CHAIN_KEY: {"invoice_lifetime_seconds": None, "underpayment_tolerance_percent": None}},
        )
        CHECKS.require(read_saved_terms(cleared) == {FORK_CHAIN_KEY: (None, None)},
              message=f"the defaults did not clear: {cleared}")  # fmt: skip
        await page.context.close()


# ---- Watcher silence (scenario 9) ----

# The API alerts after 120 s without a tick and checks once a minute: about three minutes, with slack.
WATCHER_SILENT_ALERT_TIMEOUT_SECONDS = 330
WATCHER_NOT_TICKING_ALERT_COUNT_STATEMENT = (
    "SELECT count(*) FROM account_events WHERE event_type = 'operator.alert' "
    "AND data->>'kind' = 'watcher_not_ticking' AND account_id IS NOT NULL"
)


async def scenario_watcher_silence_alerts_the_operator(context: ForkStack, *, browser: Browser) -> dict[str, object]:
    """With the watcher stopped, the API records one ``watcher_not_ticking`` operator alert on the operator's account
    (what its /activity streams); the watcher then starts again."""
    del browser
    # An earlier scenario's watcher pause may already have raised it, and then this stop counts as the same problem.
    earlier_alert_count = (await context.database.run_sql(WATCHER_NOT_TICKING_ALERT_COUNT_STATEMENT)).strip()
    CHECKS.require(
        earlier_alert_count == "0",
        message=f"{earlier_alert_count} watcher_not_ticking alerts before the watcher stopped",
    )
    started = time.monotonic()
    await context.compose.run("stop", "watcher")
    try:
        while (await context.database.run_sql(WATCHER_NOT_TICKING_ALERT_COUNT_STATEMENT)).strip() == "0":
            CHECKS.require(
                time.monotonic() - started < WATCHER_SILENT_ALERT_TIMEOUT_SECONDS,
                message="no watcher_not_ticking alert",
            )
            await asyncio.sleep(2)
    finally:
        await context.compose.run("up", "-d", "--wait", "watcher")
    alert_count = (await context.database.run_sql(WATCHER_NOT_TICKING_ALERT_COUNT_STATEMENT)).strip()
    CHECKS.require(alert_count == "1", message=f"{alert_count} watcher_not_ticking alerts recorded, not 1")
    alert_seconds = f"{time.monotonic() - started:.0f}"
    context.log.write("watcher_not_ticking_alert_recorded", seconds=alert_seconds)
    return {"alert_seconds": alert_seconds}


class BrowserScenarios:
    """This flow's scenarios, in one Chromium."""

    def __init__(self, stack: ForkStack, *, browser: Browser) -> None:
        self.stack = stack
        self.browser = browser
        # Made at import, so the stack's warm-up gives each the native coin.
        self.stack.accounts.add(*PAYER_ACCOUNTS)

    def scenarios(self) -> Scenarios:
        return {
            "scenario_account_form_usdc_paid_with_browser_wallet": partial(
                scenario_account_form_usdc_paid_with_browser_wallet, self.stack, browser=self.browser
            ),
            "scenario_eur_invoice_underpaid_then_wallet_top_up": partial(
                scenario_eur_invoice_underpaid_then_wallet_top_up, self.stack, browser=self.browser
            ),
            "scenario_overpaid_refunded_by_itself": partial(
                scenario_overpaid_refunded_by_itself, self.stack, browser=self.browser
            ),
            "scenario_underpaid_refund_requested_on_page_after_the_window": partial(
                scenario_underpaid_refund_requested_on_page_after_the_window, self.stack, browser=self.browser
            ),
            "scenario_quantity_link_two_payers_then_sold_out": partial(
                scenario_quantity_link_two_payers_then_sold_out, self.stack, browser=self.browser
            ),
            "scenario_wrong_coin_shown_and_sent_back": partial(
                scenario_wrong_coin_shown_and_sent_back, self.stack, browser=self.browser
            ),
            "scenario_i_paid_checks_the_chain": partial(
                scenario_i_paid_checks_the_chain, self.stack, browser=self.browser
            ),
            "scenario_send_lock_survives_a_reload": partial(
                scenario_send_lock_survives_a_reload, self.stack, browser=self.browser
            ),
            "scenario_settings_per_chain_defaults_and_sheet_widths": partial(
                scenario_settings_per_chain_defaults_and_sheet_widths, self.stack, browser=self.browser
            ),
            # Last: it stops the watcher for about three minutes.
            "scenario_watcher_silence_alerts_the_operator": partial(
                scenario_watcher_silence_alerts_the_operator, self.stack, browser=self.browser
            ),
        }


async def main() -> int:
    command = FlowCommand(flow_name="browser_flow", description=(__doc__ or "").splitlines()[0])
    options = command.parse_options()
    stack = ForkStack(options.scratch_folder, keep_stack=options.keep_stack)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            scenarios = command.select_scenarios(
                BrowserScenarios(stack, browser=browser).scenarios(), scenario_names=options.scenario_names
            )
            return await stack.run_scenarios(scenarios, browser=browser)
        finally:
            await browser.close()


if __name__ == "__main__":
    sys.exit(uvloop.run(main()))
