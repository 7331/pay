"""Mixed-network end-to-end run on two anvil forks, Polygon and Arbitrum One (PLAN.md sections 12 and 15). Run by hand
when the payer-picks-the-network flow changes:

    PAY_E2E_FORK_CHAIN=mixed uv run --project backend python e2e/mixed_network_flow.py \\
        [--scratch-folder DIR] [--keep-stack] [--scenario NAME]

`PAY_E2E_STACK_NAME`, `PAY_E2E_API_PORT`, `PAY_E2E_ANVIL_PORT` and `PAY_E2E_ANVIL_ARBITRUM_PORT` give parallel runs their
own stack (e2e/fork_stack.py). The stack, the signed-up account (a virtual passkey in headless Chromium), the watcher and
the operator's sweeps are the real system; payers are fresh local keys and the money is fork money. Pages run at 390 px.
Both networks read live prices over public endpoints, so the quotes are real and move.

1. Estimates (API): an account invoice offers coins on both networks. It names no network (`chain` is null) until the
   pick; its options start with the first network asked for, whichever that is (the stored `chain_key` is that one's
   too), and a pick names the picked one. Every option is priced by its own network's Chainlink feed (read here
   independently over the same public endpoints), the same stablecoin asks the same on both, and the quote after a pick
   uses the picked network's price.
2. Quantity-1 link, two payers on different networks at once: exactly one 201 and one 409 `sold_out`; the slot stays held
   (the page says "All taken for now", a later request is refused too); once the holder's invoice expires unpaid the slot
   is free again (the account's view says so, the page offers both networks again) and a payer takes it by tapping.
3. A visitor makes a $5 invoice on `/` (both networks ticked), the payer sees "USDC · Polygon" and "USDC · Arbitrum" rows
   side by side and no address; the forward button names the coin and the network before the address shows; the payer
   picks Arbitrum USDC, sends it with the Arbitrum fork slowed down: "Confirming", then "Paid", then the operator's sweep
   is final on Arbitrum and the destination holds the USDC there and none on Polygon.
4. The same on Polygon: Polygon USDC picked, paid, swept.
5. The pair is one-way: two picks of different networks at the same moment get one 200 and one 409
   `invoice_state_conflict`, the invoice keeps the winner's network, and the same pick again is refused; a second
   browser tab left on the picker is told a coin was already picked and then shows only the winner's network.
6. A signed-in maker ticks coins per network on `/` (Polygon USDC and USDC.e, Arbitrum ETH and USDT); the account's saved
   coins are exactly those, the invoice offers exactly those four pairs, and a reload of `/` shows them again.
7. A coin-priced maker (currency USDC) starts with two networks, the currency leaves one network, and the maker switches
   it to Arbitrum: the invoice is made on Arbitrum.
8. Per-network defaults (API): with 60 minutes and 0.5% saved on Polygon and 20 minutes and 2% on Arbitrum, an invoice
   offering both made without terms waits 60 minutes for the pick, keeps both networks' terms, and the Arbitrum pick
   gives it 20 minutes from the pick and 2%, even after the settings changed; a Polygon-only one gets 60 minutes and
   0.5%.

Screenshots, the log and the results go to the scratch folder. Nothing is sent to a real network.
"""

from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
import re
import sys

from browser_scenario_run import PAYER_PHONE_VIEWPORT, BrowserScenarioRun
from eth_abi import decode
from eth_account import Account
from eth_account.signers.local import LocalAccount
from flow_checks import FlowChecks
from flow_command import FlowCommand, Scenarios
from fork_chains import ForkChain, ForkChains
from fork_stack import ForkStack
from fork_stack_settings import ForkStackSettings
from gateway_pages import GatewayPages
import httpx
from playwright.async_api import Browser, Page, Route, async_playwright, expect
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
USDC_BASE_UNITS = NETWORK.usdc_base_units
POLYGON_CHAIN = CHAINS.polygon
ARBITRUM_CHAIN = CHAINS.arbitrum

# Made at import, so the stack's warm-up gives each native coin on both networks (ForkStack.warm_fork_state).
MIXED_PAYER_ACCOUNTS = [Account.create() for _ in range(6)]
ARBITRUM_NETWORK_NAME = ARBITRUM_CHAIN.display_name
POLYGON_NETWORK_NAME = POLYGON_CHAIN.display_name
# Without a live price the quote refuses, so a chain's feed is read independently over the endpoints the API uses.
LATEST_ROUND_DATA_SELECTOR = "0xfeaf968c"
DECIMALS_SELECTOR = "0x313ce567"
# Public feeds move between the API's read and this one; a few percent still tells one network's feed from another's.
LIVE_PRICE_TOLERANCE = Decimal("0.03")
SLOWED_BLOCK_SECONDS = 10


# ---- Small readers and the API ----


def list_offered_pairs(invoice_or_link: dict[str, object]) -> list[tuple[str, str]]:
    """(chain key, coin symbol) of every payment option, in the order the API gave them."""
    options = invoice_or_link["payment_options"]
    CHECKS.require(isinstance(options, list), message=f"payment_options is {options!r}")
    return [(dict(option["chain"])["id"], dict(option["asset"])["symbol"]) for option in options]  # ty: ignore[no-matching-overload, not-subscriptable]


def read_option_amount(invoice_or_link: dict[str, object], *, chain: ForkChain, asset_symbol: str) -> Decimal:
    for option in invoice_or_link["payment_options"]:  # ty: ignore[not-iterable]
        if dict(option["chain"])["id"] == chain.chain_key and dict(option["asset"])["symbol"] == asset_symbol:  # ty: ignore[no-matching-overload, not-subscriptable]
            CHECKS.require(option["amount"] is not None, message=f"{asset_symbol} on {chain.chain_key} has no amount")  # ty: ignore[not-subscriptable]
            return Decimal(str(option["amount"]))  # ty: ignore[not-subscriptable]
    raise AssertionError(f"no option {asset_symbol} on {chain.chain_key}")


async def create_public_invoice_on_both_networks(
    context: ForkStack,
    *,
    destination: str,
    accepted_assets: dict[str, list[str]],
    price_amount: str = "5",
    note: str = "",
) -> dict[str, object]:
    """What `/` posts signed out: a USD amount on both networks with the maker's exact coins on each."""
    reply = await context.http_client.post(
        f"{API_URL}/public/invoices",
        json={"price": {"amount": price_amount, "currency": "USD"}, "destination_address": destination, "note": note,
              "accepted_assets": accepted_assets},
    )  # fmt: skip
    CHECKS.require(reply.status_code == 201, message=f"public invoice: {reply.status_code} {reply.text}")
    return reply.json()


async def check_nothing_to_pay_to_before_the_pick(context: ForkStack, invoice: dict[str, object]) -> None:
    """No network, address, payment URI or QR until the payer's one tap names the coin and the network."""
    invoice_id = str(invoice["id"])
    CHECKS.require(invoice["status"] == "awaiting_asset", message=f"new invoice status {invoice['status']}")
    CHECKS.require(
        invoice["deposit_address"] is None and invoice["payment_uri"] is None,
        message="an address shows before the pick",
    )
    CHECKS.require(invoice["asset"] is None, message=f"an asset shows before the pick: {invoice['asset']}")
    CHECKS.require(invoice["chain"] is None, message=f"a network shows before the pick: {invoice['chain']}")
    CHECKS.require(bool(invoice["payment_options"]), message="no payment option is offered before the pick")
    row = await read_invoice_row(context, invoice_id)
    CHECKS.require(
        row["deposit_address"] == "", message=f"the database holds a deposit {row['deposit_address']} before the pick"
    )
    qr_reply = await context.http_client.get(f"{API_URL}/public/invoices/{invoice_id}/qr.svg")
    CHECKS.require(qr_reply.status_code == 409, message=f"a QR before the pick answered {qr_reply.status_code}")


async def read_invoice_row(context: ForkStack, invoice_id: str) -> dict[str, str]:
    if not re.fullmatch(r"inv_[0-9A-Za-z]+", invoice_id):
        raise AssertionError(f"not an invoice id: {invoice_id!r}")
    row = await context.database.run_sql(
        f"SELECT chain_key, coalesce(asset_symbol, ''), coalesce(deposit_address, ''), status FROM invoices WHERE id = '{invoice_id}'",  # noqa: S608
    )
    chain_key, asset_symbol, deposit_address, status = row.split("|")
    return {"chain_key": chain_key, "asset_symbol": asset_symbol, "deposit_address": deposit_address, "status": status}


async def pick_pair(
    context: ForkStack, invoice_id: str, *, chain: ForkChain, asset_symbol: str = "USDC"
) -> httpx.Response:
    return await context.http_client.post(
        f"{API_URL}/public/invoices/{invoice_id}/payment-option",
        json={"asset_symbol": asset_symbol, "chain_id": chain.chain_key},
    )


async def read_live_feed_price_usd(chain: ForkChain, feed_address: str) -> Decimal:
    """A Chainlink feed's answer read straight from the public endpoints the API reads, never through the fork."""
    failures: list[str] = []
    for rpc_url in chain.live_price_rpc_urls:
        try:
            async with httpx.AsyncClient(timeout=20) as public_client:
                replies = [
                    (await public_client.post(
                        rpc_url,
                        json={"jsonrpc": "2.0", "id": 1, "method": "eth_call",
                              "params": [{"to": feed_address, "data": selector}, "latest"]},
                    )).json()["result"]
                    for selector in (LATEST_ROUND_DATA_SELECTOR, DECIMALS_SELECTOR)
                ]  # fmt: skip
        except (httpx.HTTPError, KeyError, ValueError) as error:
            failures.append(f"{rpc_url}: {type(error).__name__} {error}")
            continue
        answer = decode(["uint80", "int256", "uint256", "uint256", "uint80"], bytes.fromhex(replies[0][2:]))[1]
        return Decimal(answer).scaleb(-int(replies[1], 16))
    raise AssertionError(f"no live price for {feed_address} on {chain.name}: {failures}")


def check_close(
    actual: Decimal, expected: Decimal, *, description: str, tolerance: Decimal = LIVE_PRICE_TOLERANCE
) -> None:
    CHECKS.require(
        abs(actual - expected) <= expected * tolerance,
        message=f"{description}: {actual}, independent reading {expected}",
    )


# ---- Chain proof ----


async def read_transaction_status(context: ForkStack, transaction_hash: str, *, chain: ForkChain) -> str | None:
    receipt = await context.clients[chain.chain_key].call("eth_getTransactionReceipt", transaction_hash)
    return str(dict(receipt)["status"]) if isinstance(receipt, dict) else None  # ty: ignore[no-matching-overload]


async def check_transaction_succeeded_only_on(
    context: ForkStack, transaction_hash: str, *, chain: ForkChain, other_chain: ForkChain
) -> None:
    status = await read_transaction_status(context, transaction_hash, chain=chain)
    CHECKS.require(status == "0x1", message=f"{transaction_hash} on {chain.name}: status {status}")
    other_status = await read_transaction_status(context, transaction_hash, chain=other_chain)
    CHECKS.require(
        other_status is None, message=f"{transaction_hash} also exists on {other_chain.name}: status {other_status}"
    )


async def send_usdc_from_payer(
    context: ForkStack, payer: LocalAccount, *, chain: ForkChain, deposit_address: str, base_units: int
) -> str:
    """Fund the payer's key with USDC (mined at the normal pace), then send it to the deposit; the hash, unmined."""
    await context.clients[chain.chain_key].fund_with_usdc(payer.address, base_units=base_units)
    return await context.clients[chain.chain_key].send_transaction(
        sender=payer.address, to=chain.usdc_address,
        data=context.chain.build_erc20_transfer_data(deposit_address, base_units=base_units),
    )  # fmt: skip


async def check_paid_and_swept_on(
    context: ForkStack, invoice_id: str, *, chain: ForkChain, other_chain: ForkChain, destination: str,
    payment_hash: str,
) -> dict[str, object]:  # fmt: skip
    """The invoice is paid with one final sweep on ``chain``: the destination holds the amount there and nothing on the
    other network, and both the payment's and the sweep's transactions succeeded on ``chain`` only."""
    invoice = await context.api.wait_for_invoice(
        invoice_id, description="final sweep", condition=context.api.is_last_sweep_final, signed_out=True
    )
    CHECKS.require(invoice["status"] == "paid", message=f"{invoice_id} status {invoice['status']}")
    CHECKS.require(dict(invoice["chain"])["id"] == chain.chain_key, message=f"{invoice_id} chain {invoice['chain']}")  # ty: ignore[no-matching-overload]
    amount_base_units = context.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
    destination_balance = await context.clients[chain.chain_key].read_usdc_balance(destination)
    CHECKS.require(
        destination_balance == amount_base_units, message=f"destination holds {destination_balance} on {chain.name}"
    )
    other_balance = await context.clients[other_chain.chain_key].read_usdc_balance(destination)
    CHECKS.require(other_balance == 0, message=f"destination holds {other_balance} on {other_chain.name}")
    sweep_hash = str(invoice["sweeps"][-1]["transaction_hash"])  # ty: ignore[not-subscriptable]
    await check_transaction_succeeded_only_on(context, payment_hash, chain=chain, other_chain=other_chain)
    await check_transaction_succeeded_only_on(context, sweep_hash, chain=chain, other_chain=other_chain)
    context.log.write(
        "paid_and_swept", invoice_id=invoice_id, chain=chain.chain_key, payment_hash=payment_hash, sweep_hash=sweep_hash,
        destination_base_units=destination_balance,
    )  # fmt: skip
    return {"invoice_id": invoice_id, "chain": chain.chain_key, "payment_tx": payment_hash, "sweep_tx": sweep_hash,
            "sweep_status": "0x1", "destination_usdc_base_units": destination_balance}  # fmt: skip


# ---- What the pages show ----


async def check_phone_page_fits(page: Page, *, description: str) -> None:
    CHECKS.require(page.viewport_size == PAYER_PHONE_VIEWPORT, message=f"{description}: viewport {page.viewport_size}")
    CHECKS.require(not await PAGES.scrolls_sideways(page), message=f"{description} scrolls sideways at 390 px")


async def check_network_rows_side_by_side(payer_page: Page, *, symbol: str) -> None:
    """The same coin on both networks: two rows, one beside the other, each labelled with its network."""
    await expect(payer_page.get_by_text(f"{symbol} · {POLYGON_NETWORK_NAME}", exact=True)).to_be_visible(timeout=30_000)
    await expect(payer_page.get_by_text(f"{symbol} · {ARBITRUM_NETWORK_NAME}", exact=True)).to_be_visible()
    row_keys = await payer_page.locator('[data-testid^="coin_option_"]').evaluate_all(
        "rows => rows.map(row => row.dataset.testid)"
    )
    positions = [row_keys.index(f"coin_option_{symbol}_{chain.chain_key}") for chain in (POLYGON_CHAIN, ARBITRUM_CHAIN)]
    CHECKS.require(abs(positions[0] - positions[1]) == 1, message=f"the {symbol} rows are not adjacent: {row_keys}")


async def pick_row_and_check_forward_button(payer_page: Page, *, chain: ForkChain, asset_symbol: str) -> None:
    """Tap a coin row: the forward button names the coin and the network, and no address or QR is on the page yet."""
    await payer_page.get_by_test_id(f"coin_option_{asset_symbol}_{chain.chain_key}").click()
    await PAGES.expect_pay_with_coin_button_text(payer_page, asset_symbol=asset_symbol, chain_name=chain.display_name)
    CHECKS.require(
        await payer_page.get_by_test_id("invoice_deposit_address").count() == 0
        and await payer_page.get_by_test_id("invoice_qr").count() == 0,
        message="the address or QR shows before the forward tap",
    )


async def commit_pick_and_read_deposit(payer_page: Page) -> str:
    """The forward tap (the payer's confirmation of coin and network), then the send screen's deposit address."""
    await payer_page.click("#pay_with_coin_button")
    await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)
    await PAGES.wait_for_status(payer_page, title="Awaiting payment", timeout_milliseconds=30_000)
    return str(await payer_page.get_by_test_id("invoice_deposit_address").text_content()).strip()


async def create_invoice_as_visitor_on_front_page(run: BrowserScenarioRun, *, destination: str) -> str:
    """A signed-out visitor on `/` at phone width: the receiver, the $5 chip and "Create link" with both networks ticked
    as they come; returns the invoice's link from the share overlay."""
    visitor_page = await run.open_phone_page()
    await visitor_page.goto(f"{PUBLIC_BASE_URL}/")
    await expect(visitor_page.locator("#account_sheet_trigger")).to_have_text("Sign in")
    await expect(visitor_page.locator("#create_button")).to_be_enabled()
    await expect(visitor_page.locator("#accepted_networks_summary")).to_contain_text(POLYGON_NETWORK_NAME)
    await expect(visitor_page.locator("#accepted_networks_summary")).to_contain_text(ARBITRUM_NETWORK_NAME)
    await visitor_page.get_by_test_id("quick_amount_5").click()
    await visitor_page.fill("#receiver_address_input", destination)
    await check_phone_page_fits(visitor_page, description="the front page")
    await run.take_screenshot(visitor_page, moment="visitor_front_page_two_networks")
    await visitor_page.click("#create_button")
    link_url = await run.read_link_from_share_overlay(visitor_page, who="visitor")
    await visitor_page.context.close()
    return link_url


def check_no_page_errors_except_conflicts(run: BrowserScenarioRun) -> None:
    """A refused pick is a 409 the browser logs as a console error; any other page error fails the run."""
    unexpected = [error for error in run.page_errors if "status of 409" not in error]
    CHECKS.require(not unexpected, message=f"the pages reported errors: {unexpected}")


# ---- Scenarios ----


async def scenario_estimates_follow_the_stored_first_chain_and_each_networks_own_feed(
    context: ForkStack,
) -> dict[str, object]:  # fmt: skip
    """1. The offered networks before and after the pick, and per-network prices (API)."""
    destination = Account.create().address
    symbols_by_chain = {POLYGON_CHAIN.chain_key: ["POL", "USDC"], ARBITRUM_CHAIN.chain_key: ["ETH", "USDC"]}
    pol_price = await read_live_feed_price_usd(POLYGON_CHAIN, POLYGON_CHAIN.native_usd_feed_address)
    eth_price = await read_live_feed_price_usd(ARBITRUM_CHAIN, ARBITRUM_CHAIN.native_usd_feed_address)
    CHECKS.require(
        abs(pol_price - eth_price) > 1, message=f"POL {pol_price} and ETH {eth_price} cannot tell their feeds apart"
    )
    results: dict[str, object] = {"independent_pol_usd": str(pol_price), "independent_eth_usd": str(eth_price)}
    for first_chain, second_chain, native_symbol, native_price in (
        (ARBITRUM_CHAIN, POLYGON_CHAIN, "ETH", eth_price),
        (POLYGON_CHAIN, ARBITRUM_CHAIN, "POL", pol_price),
    ):
        accepted_assets = {chain.chain_key: symbols_by_chain[chain.chain_key] for chain in (first_chain, second_chain)}
        reply = await context.http_client.post(
            f"{API_URL}/invoices", headers=context.api.account_headers,
            json={"price": {"amount": "7", "currency": "USD"}, "accepted_assets": accepted_assets,
                  "destination_address": destination},
        )  # fmt: skip
        CHECKS.require(reply.status_code == 201, message=f"account invoice: {reply.status_code} {reply.text}")
        invoice = reply.json()
        invoice_id = str(invoice["id"])
        # No network before the pick, though one is stored: the options carry them, the first one asked for first.
        await check_nothing_to_pay_to_before_the_pick(context, invoice)
        offered_pairs = [(chain_key, symbol) for chain_key, symbols in accepted_assets.items() for symbol in symbols]
        CHECKS.require(list_offered_pairs(invoice) == offered_pairs, message=f"offered {list_offered_pairs(invoice)}")
        CHECKS.require(
            (await read_invoice_row(context, invoice_id))["chain_key"] == first_chain.chain_key,
            message="stored chain key",
        )
        # Each network's own feed: the native coin by the independent reading, the stablecoin exactly at its peg.
        for chain, symbol, price in ((POLYGON_CHAIN, "POL", pol_price), (ARBITRUM_CHAIN, "ETH", eth_price)):
            check_close(
                read_option_amount(invoice, chain=chain, asset_symbol=symbol),
                Decimal(7) / price,
                description=f"{symbol} on {chain.name} for $7",
            )
            CHECKS.require(read_option_amount(invoice, chain=chain, asset_symbol="USDC") == Decimal("7.00"),
                  message=f"USDC on {chain.name} is {read_option_amount(invoice, chain=chain, asset_symbol='USDC')}")  # fmt: skip
        # The pick prices on the picked network and stores it there.
        picked = await pick_pair(context, invoice_id, chain=first_chain, asset_symbol=native_symbol)
        CHECKS.require(picked.status_code == 200, message=f"pick {native_symbol}: {picked.status_code} {picked.text}")
        picked_view = picked.json()
        CHECKS.require(
            dict(picked_view["chain"])["id"] == first_chain.chain_key, message=f"picked chain {picked_view['chain']}"
        )
        CHECKS.require(
            picked_view["payment_options"] == [],
            message=f"still offers {picked_view['payment_options']} after the pick",
        )
        check_close(Decimal(str(dict(picked_view["quote"])["asset_price_usd"])), native_price,
                    description=f"{native_symbol} quote price")  # fmt: skip
        check_close(Decimal(str(picked_view["amount_due"])), Decimal(7) / native_price,
                    description=f"{native_symbol} amount due")  # fmt: skip
        row = await read_invoice_row(context, invoice_id)
        CHECKS.require(
            row["chain_key"] == first_chain.chain_key and row["asset_symbol"] == native_symbol, message=f"stored {row}"
        )
        results[first_chain.name] = {"invoice_id": invoice_id, "amount_due": picked_view["amount_due"],
                                     "quote_price_usd": dict(picked_view["quote"])["asset_price_usd"]}  # fmt: skip
    return results


async def scenario_quantity_one_link_races_two_networks_and_frees_the_slot_after_expiry(
    context: ForkStack, *, browser: Browser
) -> dict[str, object]:  # fmt: skip
    """2. A quantity-1 link, two payers on different networks, the slot held, then freed by a zero-pay expiry."""
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="link_race")
    destination = Account.create().address
    link_reply = await context.http_client.post(
        f"{API_URL}/payment-links", headers=context.api.account_headers,
        json={"price": {"amount": "5", "currency": "USD"},
              "accepted_assets": {POLYGON_CHAIN.chain_key: ["USDC"], ARBITRUM_CHAIN.chain_key: ["USDC"]},
              "quantity": 1, "destination_address": destination, "lifetime_seconds": 300,
              "note": "Mixed e2e: the last one"},
    )  # fmt: skip
    CHECKS.require(link_reply.status_code == 201, message=f"payment link: {link_reply.status_code} {link_reply.text}")
    link_id = str(link_reply.json()["id"])
    link_url = f"{PUBLIC_BASE_URL}/l/{link_id}"
    CHECKS.require(sorted(list_offered_pairs(link_reply.json())) == sorted(
        [(POLYGON_CHAIN.chain_key, "USDC"), (ARBITRUM_CHAIN.chain_key, "USDC")]), message="the link's payment options")  # fmt: skip

    slot_url = f"{API_URL}/public/payment-links/{link_id}/invoices"
    replies = await context.api.post_at_once([
        (slot_url, {"asset_symbol": "USDC", "chain_id": POLYGON_CHAIN.chain_key}),
        (slot_url, {"asset_symbol": "USDC", "chain_id": ARBITRUM_CHAIN.chain_key}),
    ])  # fmt: skip
    statuses = [reply.status_code for reply in replies]
    context.log.write("link_race", statuses=statuses, codes=[reply.json().get("code") for reply in replies])
    CHECKS.require(sorted(statuses) == [201, 409], message=f"two networks racing for the last slot answered {statuses}")
    winning_reply = next(reply for reply in replies if reply.status_code == 201)
    losing_reply = next(reply for reply in replies if reply.status_code == 409)
    CHECKS.require(losing_reply.json()["code"] == "sold_out", message=f"the losing request: {losing_reply.text}")
    holder_invoice_id = str(winning_reply.json()["id"])
    winning_chain = POLYGON_CHAIN if statuses[0] == 201 else ARBITRUM_CHAIN
    CHECKS.require(
        dict(winning_reply.json()["chain"])["id"] == winning_chain.chain_key,
        message=f"holder chain {winning_reply.json()['chain']}",
    )
    CHECKS.require(
        (await read_invoice_row(context, holder_invoice_id))["chain_key"] == winning_chain.chain_key,
        message="holder stored chain",
    )
    invoice_count = await context.database.run_sql(f"SELECT count(*) FROM invoices WHERE payment_link_id = '{link_id}'")  # noqa: S608
    CHECKS.require(invoice_count == "1", message=f"the link has {invoice_count} invoices, wanted 1")

    # The slot stays held while the holder's invoice is open and unpaid.
    async def read_link() -> dict[str, object]:
        reply = await context.http_client.get(f"{API_URL}/payment-links/{link_id}", headers=context.api.account_headers)
        reply.raise_for_status()
        return reply.json()

    held_link = await read_link()
    CHECKS.require(held_link["status"] == "all_taken" and held_link["slots_held"] == 1 and held_link["slots_left"] == 0,
          message=f"held link {held_link['status']} {held_link['slots_held']} {held_link['slots_left']}")  # fmt: skip
    CHECKS.require(held_link["paid_count"] == 0, message=f"paid_count {held_link['paid_count']}")
    for chain in (POLYGON_CHAIN, ARBITRUM_CHAIN):
        refused = await context.http_client.post(slot_url, json={"asset_symbol": "USDC", "chain_id": chain.chain_key})
        CHECKS.require(
            refused.status_code == 409 and refused.json()["code"] == "sold_out",
            message=f"{chain.name}: {refused.status_code}",
        )
    payer_page = await run.open_phone_page()
    await payer_page.goto(link_url)
    await expect(payer_page.get_by_test_id("payment_link_status")).to_have_text("All taken for now", timeout=30_000)
    CHECKS.require(
        await payer_page.locator('[data-testid^="coin_option_"]').count() == 0, message="an all-taken link shows coins"
    )
    await check_phone_page_fits(payer_page, description="the all-taken link page")
    await run.take_screenshot(payer_page, moment="link_all_taken")

    # Zero-pay expiry frees it (the deadline moved like polygon_fork_flow's late scenario; the watcher expires it).
    await context.database.run_sql(
        f"UPDATE invoices SET expires_at = now() - interval '1 second' WHERE id = '{holder_invoice_id}'"  # noqa: S608
    )
    expired_invoice = await context.api.wait_for_invoice(
        holder_invoice_id, description="expired", condition=lambda current: current["status"] == "expired"
    )
    CHECKS.require(
        not expired_invoice["has_late_payment"] and not expired_invoice["payments"],
        message="the holder's invoice saw money",
    )
    freed_link = await read_link()
    CHECKS.require(freed_link["status"] == "open" and freed_link["slots_held"] == 0 and freed_link["slots_left"] == 1,
          message=f"freed link {freed_link['status']} {freed_link['slots_held']} {freed_link['slots_left']}")  # fmt: skip

    # A payer takes the freed slot in the browser, on Arbitrum: the tap names coin and network, then the address.
    await payer_page.reload()
    await expect(payer_page.get_by_test_id("payment_link_status")).to_have_text("Choose how to pay", timeout=30_000)
    await check_network_rows_side_by_side(payer_page, symbol="USDC")
    CHECKS.require(
        await payer_page.get_by_test_id("invoice_deposit_address").count() == 0, message="a link page shows an address"
    )
    await check_phone_page_fits(payer_page, description="the freed link page")
    await pick_row_and_check_forward_button(payer_page, chain=ARBITRUM_CHAIN, asset_symbol="USDC")
    await run.take_screenshot(payer_page, moment="link_freed_arbitrum_picked")
    await payer_page.click("#pay_with_coin_button")
    await payer_page.wait_for_url(re.compile(r"/i/inv_"))
    await expect(payer_page.get_by_test_id("invoice_deposit_address")).to_be_visible(timeout=30_000)
    await check_phone_page_fits(payer_page, description="the taken slot's send screen")
    taken_invoice_id = PAGES.read_invoice_id(payer_page.url)
    taken_invoice = await context.api.read_invoice(taken_invoice_id)
    CHECKS.require(
        dict(taken_invoice["chain"])["id"] == ARBITRUM_CHAIN.chain_key, message=f"taken chain {taken_invoice['chain']}"
    )
    CHECKS.require(
        taken_invoice["payment_link_id"] == link_id, message=f"taken invoice link {taken_invoice['payment_link_id']}"
    )
    CHECKS.require((await read_link())["slots_held"] == 1, message="the freed slot was not taken")
    await run.take_screenshot(payer_page, moment="link_freed_slot_taken_send_screen")
    await payer_page.context.close()
    run.check_no_page_errors()
    return {"link_id": link_id, "race_statuses": statuses, "holder_invoice": holder_invoice_id,
            "holder_chain": winning_chain.chain_key, "holder_final_status": expired_invoice["status"],
            "taken_invoice": taken_invoice_id, "screenshots": run.screenshot_paths}  # fmt: skip


async def pay_invoice_through_the_payer_page(
    run: BrowserScenarioRun, *, chain: ForkChain, other_chain: ForkChain, payer: LocalAccount, link_url: str,
    destination: str, slows_the_chain: bool,
) -> dict[str, object]:  # fmt: skip
    """A payer on `/i/...` at 390 px: both networks' USDC side by side with no address, the pick, the forward button, the
    send screen, a USDC transfer on ``chain`` ("Confirming" then "Paid"), the final sweep on ``chain`` only."""
    context = run.stack
    invoice_id = PAGES.read_invoice_id(link_url)
    await check_nothing_to_pay_to_before_the_pick(context, await context.api.read_public_invoice(invoice_id))
    payer_page = await run.open_phone_page()
    await payer_page.goto(link_url)
    await PAGES.wait_for_status(payer_page, title="Choose how to pay", timeout_milliseconds=30_000)
    await check_network_rows_side_by_side(payer_page, symbol="USDC")
    CHECKS.require(
        await payer_page.get_by_test_id("invoice_deposit_address").count() == 0,
        message="an address shows before the pick",
    )
    await check_phone_page_fits(payer_page, description="the coin choice")
    await run.take_screenshot(payer_page, moment=f"{chain.name}_choice_two_networks")
    await pick_row_and_check_forward_button(payer_page, chain=chain, asset_symbol="USDC")
    await check_phone_page_fits(payer_page, description="the picked coin")
    await run.take_screenshot(payer_page, moment=f"{chain.name}_picked_forward_button")
    deposit_address = await commit_pick_and_read_deposit(payer_page)
    invoice = await context.api.read_public_invoice(invoice_id)
    CHECKS.require(
        deposit_address == invoice["deposit_address"],
        message=f"page {deposit_address}, API {invoice['deposit_address']}",
    )
    CHECKS.require(dict(invoice["chain"])["id"] == chain.chain_key, message=f"picked chain {invoice['chain']}")
    CHECKS.require(
        (await read_invoice_row(context, invoice_id))["chain_key"] == chain.chain_key,
        message="stored chain after the pick",
    )
    await check_phone_page_fits(payer_page, description="the send screen")
    await run.take_screenshot(payer_page, moment=f"{chain.name}_send_screen")
    base_units = context.chain.to_base_units(str(invoice["amount_due"]), decimals=6)
    CHECKS.require(base_units == 5 * USDC_BASE_UNITS, message=f"a $5 USDC invoice asks {base_units} base units")
    await context.clients[chain.chain_key].fund_with_usdc(payer.address, base_units=base_units)
    try:
        if slows_the_chain:
            # Blocks every few seconds: the payment is mined, seen at `latest`, and final two blocks later.
            await context.clients[chain.chain_key].call("evm_setIntervalMining", SLOWED_BLOCK_SECONDS)
        payment_hash = await context.clients[chain.chain_key].send_transaction(
            sender=payer.address, to=chain.usdc_address,
            data=context.chain.build_erc20_transfer_data(deposit_address, base_units=base_units),
        )  # fmt: skip
        if slows_the_chain:
            await PAGES.wait_for_status(payer_page, title="Confirming", timeout_milliseconds=60_000)
            await expect(payer_page.get_by_test_id("invoice_confirming_amount")).to_contain_text("USDC received")
            await check_phone_page_fits(payer_page, description="the confirming screen")
            await run.take_screenshot(payer_page, moment=f"{chain.name}_confirming")
    finally:
        await context.clients[chain.chain_key].resume_mining()
    await context.clients[chain.chain_key].wait_for_receipt(payment_hash)
    await PAGES.wait_for_status(payer_page, title="Paid", timeout_milliseconds=90_000)
    await check_phone_page_fits(payer_page, description="the paid screen")
    await run.take_screenshot(payer_page, moment=f"{chain.name}_paid")
    await payer_page.context.close()
    proof = await check_paid_and_swept_on(
        context, invoice_id, chain=chain, other_chain=other_chain, destination=destination, payment_hash=payment_hash
    )
    run.check_no_page_errors()
    return {**proof, "deposit_address": deposit_address, "screenshots": run.screenshot_paths}


async def scenario_visitor_invoice_paid_in_arbitrum_usdc_and_swept(
    context: ForkStack, *, browser: Browser
) -> dict[str, object]:  # fmt: skip
    """3. A visitor's `/` invoice, the payer picks Arbitrum USDC: confirming, paid, swept."""
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="arbitrum_pay")
    destination = Account.create().address
    link_url = await create_invoice_as_visitor_on_front_page(run, destination=destination)
    invoice = await context.api.read_public_invoice(PAGES.read_invoice_id(link_url))
    pairs = list_offered_pairs(invoice)
    CHECKS.require(
        (POLYGON_CHAIN.chain_key, "USDC") in pairs and (ARBITRUM_CHAIN.chain_key, "USDC") in pairs,
        message=f"offered {pairs}",
    )
    return await pay_invoice_through_the_payer_page(
        run, chain=ARBITRUM_CHAIN, other_chain=POLYGON_CHAIN, payer=MIXED_PAYER_ACCOUNTS[0], link_url=link_url,
        destination=destination, slows_the_chain=True,
    )  # fmt: skip


async def scenario_visitor_invoice_paid_in_polygon_usdc_and_swept(
    context: ForkStack, *, browser: Browser
) -> dict[str, object]:  # fmt: skip
    """4. The same invoice kind, the payer picks Polygon USDC: paid, swept."""
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="polygon_pay")
    destination = Account.create().address
    invoice = await create_public_invoice_on_both_networks(
        context, destination=destination, note="Mixed e2e: Polygon pick",
        accepted_assets={POLYGON_CHAIN.chain_key: ["USDC", "POL"], ARBITRUM_CHAIN.chain_key: ["USDC", "ETH"]},
    )  # fmt: skip
    return await pay_invoice_through_the_payer_page(
        run, chain=POLYGON_CHAIN, other_chain=ARBITRUM_CHAIN, payer=MIXED_PAYER_ACCOUNTS[1], link_url=str(invoice["url"]),
        destination=destination, slows_the_chain=False,
    )  # fmt: skip


async def scenario_pair_is_one_way_and_a_racing_second_pick_is_refused(
    context: ForkStack, *, browser: Browser
) -> dict[str, object]:  # fmt: skip
    """5. Two picks at once (API), then a stale second tab (browser)."""
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="pair_one_way")
    destination = Account.create().address
    accepted_assets = {POLYGON_CHAIN.chain_key: ["USDC"], ARBITRUM_CHAIN.chain_key: ["USDC"]}
    invoice = await create_public_invoice_on_both_networks(
        context, destination=destination, accepted_assets=accepted_assets
    )
    await check_nothing_to_pay_to_before_the_pick(context, invoice)
    invoice_id = str(invoice["id"])
    payment_option_url = f"{API_URL}/public/invoices/{invoice_id}/payment-option"
    replies = await context.api.post_at_once([
        (payment_option_url, {"asset_symbol": "USDC", "chain_id": POLYGON_CHAIN.chain_key}),
        (payment_option_url, {"asset_symbol": "USDC", "chain_id": ARBITRUM_CHAIN.chain_key}),
    ])  # fmt: skip
    statuses = [reply.status_code for reply in replies]
    context.log.write("pick_race", statuses=statuses, codes=[reply.json().get("code") for reply in replies])
    CHECKS.require(sorted(statuses) == [200, 409], message=f"two picks at once answered {statuses}")
    losing_reply = next(reply for reply in replies if reply.status_code == 409)
    CHECKS.require(
        losing_reply.json()["code"] == "invoice_state_conflict", message=f"the losing pick: {losing_reply.text}"
    )
    winning_chain = POLYGON_CHAIN if statuses[0] == 200 else ARBITRUM_CHAIN
    losing_chain = ARBITRUM_CHAIN if winning_chain is POLYGON_CHAIN else POLYGON_CHAIN
    won = await context.api.read_public_invoice(invoice_id)
    CHECKS.require(dict(won["chain"])["id"] == winning_chain.chain_key, message=f"the invoice moved to {won['chain']}")
    deposit_address = won["deposit_address"]
    CHECKS.require(
        deposit_address is not None and won["status"] == "awaiting_payment", message=f"after the race {won['status']}"
    )
    for chain in (losing_chain, winning_chain):
        again = await pick_pair(context, invoice_id, chain=chain)
        CHECKS.require(again.status_code == 409 and again.json()["code"] == "invoice_state_conflict",
              message=f"a repeat pick on {chain.name}: {again.status_code} {again.text}")  # fmt: skip
    still = await read_invoice_row(context, invoice_id)
    CHECKS.require(
        still["chain_key"] == winning_chain.chain_key and still["deposit_address"] == deposit_address,
        message=f"row {still}",
    )

    # A tab that loaded the picker before the other one picked: its tap is refused and a reload shows one network only.
    await context.compose.forget_rate_limit_budgets()
    tab_invoice = await create_public_invoice_on_both_networks(
        context, destination=destination, accepted_assets=accepted_assets
    )
    tab_invoice_id = str(tab_invoice["id"])
    first_page, stale_page = await run.open_phone_page(), await run.open_phone_page()
    for page in (first_page, stale_page):
        await page.goto(str(tab_invoice["url"]))
        await PAGES.wait_for_status(page, title="Choose how to pay", timeout_milliseconds=30_000)
        await check_network_rows_side_by_side(page, symbol="USDC")
    # The stale tab's 3-second polls wait unanswered (its own requests, held in the browser), so it cannot learn of the pick.
    held_polls: list[Route] = []
    await stale_page.route(f"**/api/v1/public/invoices/{tab_invoice_id}", lambda route: held_polls.append(route))
    await stale_page.wait_for_timeout(1_000)
    await pick_row_and_check_forward_button(first_page, chain=ARBITRUM_CHAIN, asset_symbol="USDC")
    await commit_pick_and_read_deposit(first_page)
    await pick_row_and_check_forward_button(stale_page, chain=POLYGON_CHAIN, asset_symbol="USDC")
    await stale_page.click("#pay_with_coin_button")
    await expect(stale_page.get_by_role("alert")).to_contain_text(
        "A coin was already picked for this invoice", timeout=30_000
    )
    CHECKS.require(
        await stale_page.get_by_test_id("invoice_deposit_address").count() == 0,
        message="the refused tab shows an address",
    )
    await run.take_screenshot(stale_page, moment="stale_tab_refused")
    CHECKS.require(
        dict((await context.api.read_public_invoice(tab_invoice_id))["chain"])["id"] == ARBITRUM_CHAIN.chain_key,
        message="tab race winner",
    )
    await stale_page.unroute_all(behavior="ignoreErrors")
    for held_poll in held_polls:
        await held_poll.continue_()
    await stale_page.reload()
    await PAGES.expect_pay_with_coin_button_text(stale_page, asset_symbol="USDC", chain_name=ARBITRUM_NETWORK_NAME)
    await expect(stale_page.get_by_test_id("coin_choice_footnote")).to_have_text(
        f"Send on {ARBITRUM_NETWORK_NAME} only."
    )
    CHECKS.require(
        await stale_page.locator('[data-testid^="coin_option_"]').count() == 1,
        message="the reloaded tab still offers both networks",
    )
    CHECKS.require(
        await stale_page.get_by_test_id("invoice_deposit_address").count() == 0,
        message="an address shows before the confirm tap",
    )
    await check_phone_page_fits(stale_page, description="the reloaded stale tab")
    await run.take_screenshot(stale_page, moment="stale_tab_reloaded_one_network")
    await first_page.context.close()
    await stale_page.context.close()
    check_no_page_errors_except_conflicts(run)
    return {"race_invoice": invoice_id, "race_statuses": statuses, "race_winner": winning_chain.chain_key,
            "tab_invoice": tab_invoice_id, "tab_winner": ARBITRUM_CHAIN.chain_key,
            "screenshots": run.screenshot_paths}  # fmt: skip


async def tick_coins_per_network_in_the_accept_sheet(
    account_page: Page, *, wanted_by_chain: dict[str, list[str]]
) -> None:
    """Each network's coins ticked exactly as given: wanted ones first, then the rest off (one coin always stays)."""
    await account_page.click("#accepted_coins_button")
    await expect(account_page.locator("#accepted_coins_sheet")).to_be_visible()
    for wanted in (True, False):
        for chain_key, wanted_symbols in wanted_by_chain.items():
            prefix = "accepted_coin_toggle_"
            for coin_toggle in await account_page.locator(
                f'[data-testid^="{prefix}"][data-testid$="_{chain_key}"]'
            ).all():
                symbol = (
                    str(await coin_toggle.get_attribute("data-testid"))
                    .removeprefix(prefix)
                    .removesuffix(f"_{chain_key}")
                )
                is_pressed = await coin_toggle.get_attribute("aria-pressed") == "true"
                if (symbol in wanted_symbols) == wanted and is_pressed != wanted:
                    await coin_toggle.click()
    for chain_key, wanted_symbols in wanted_by_chain.items():
        ticked = [
            str(await coin_toggle.get_attribute("data-testid"))
            .removeprefix("accepted_coin_toggle_")
            .removesuffix(f"_{chain_key}")
            for coin_toggle in await account_page.locator(
                f'[data-testid^="accepted_coin_toggle_"][data-testid$="_{chain_key}"]'
            ).all()
            if await coin_toggle.get_attribute("aria-pressed") == "true"
        ]
        CHECKS.require(
            sorted(ticked) == sorted(wanted_symbols), message=f"{chain_key} ticked {ticked}, wanted {wanted_symbols}"
        )
    await account_page.click("#accepted_coins_done_button")
    await expect(account_page.locator("#accepted_coins_sheet")).to_have_count(0)


async def scenario_maker_ticks_coins_per_network_and_they_are_saved_exactly(
    context: ForkStack, *, browser: Browser
) -> dict[str, object]:  # fmt: skip
    """6. The signed-in maker's per-network ticks."""
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="maker_ticks")
    wanted = {POLYGON_CHAIN.chain_key: ["USDC", "USDC.e"], ARBITRUM_CHAIN.chain_key: ["ETH", "USDT"]}
    destination = Account.create().address
    account_page = await run.open_account_page()
    await account_page.goto(f"{PUBLIC_BASE_URL}/")
    await expect(account_page.locator("#account_sheet_trigger")).to_have_text(re.compile(r"^@"))
    await expect(account_page.locator("#create_button")).to_be_enabled()
    await expect(account_page.locator("#accepted_networks_summary")).to_contain_text(POLYGON_NETWORK_NAME)
    await expect(account_page.locator("#accepted_networks_summary")).to_contain_text(ARBITRUM_NETWORK_NAME)
    await tick_coins_per_network_in_the_accept_sheet(account_page, wanted_by_chain=wanted)
    expected_networks_summary = f"{POLYGON_NETWORK_NAME}: USDC, USDC.e · {ARBITRUM_NETWORK_NAME}: ETH, USDT"
    await expect(account_page.locator("#accepted_coins_summary")).to_have_text("USDC, USDC.e, ETH, USDT")
    await expect(account_page.locator("#accepted_networks_summary")).to_have_text(expected_networks_summary)
    await run.take_screenshot(account_page, moment="maker_ticks_set")
    await account_page.click("#change_receiver_address_button")
    await account_page.fill("#receiver_address_input", destination)
    await account_page.click("#create_button")
    link_url = await run.read_link_from_share_overlay(account_page, who="maker")
    await PAGES.close_share_overlay_and_check_payer_preview(account_page)
    invoice_id = PAGES.read_invoice_id(link_url)
    invoice = await context.api.read_invoice(invoice_id)
    expected_pairs = [(POLYGON_CHAIN.chain_key, "USDC"), (POLYGON_CHAIN.chain_key, "USDC.e"),
                      (ARBITRUM_CHAIN.chain_key, "ETH"), (ARBITRUM_CHAIN.chain_key, "USDT")]  # fmt: skip
    CHECKS.require(
        sorted(list_offered_pairs(invoice)) == sorted(expected_pairs), message=f"offered {list_offered_pairs(invoice)}"
    )
    session = (await context.http_client.get(f"{API_URL}/sessions/current", headers=context.api.account_headers)).json()
    saved_assets = {
        chain_key: chain_settings["accepted_assets"] for chain_key, chain_settings in session["chain_settings"].items()
    }
    CHECKS.require(saved_assets == wanted, message=f"saved coins {saved_assets}")
    # A new visit to `/` starts from what was saved.
    await account_page.goto(f"{PUBLIC_BASE_URL}/")
    await expect(account_page.locator("#accepted_coins_summary")).to_have_text(
        "USDC, USDC.e, ETH, USDT", timeout=30_000
    )
    await expect(account_page.locator("#accepted_networks_summary")).to_have_text(expected_networks_summary)
    await run.take_screenshot(account_page, moment="maker_ticks_after_reload")
    await account_page.context.close()
    payer_page = await run.open_phone_page()
    await payer_page.goto(link_url)
    await PAGES.wait_for_status(payer_page, title="Choose how to pay", timeout_milliseconds=30_000)
    row_keys = await payer_page.locator('[data-testid^="coin_option_"]').evaluate_all(
        "rows => rows.map(row => row.dataset.testid)"
    )
    CHECKS.require(sorted(row_keys) == sorted(f"coin_option_{symbol}_{chain_key}" for chain_key, symbol in expected_pairs),
          message=f"the payer's rows {row_keys}")  # fmt: skip
    await check_phone_page_fits(payer_page, description="the maker's four-row choice")
    await run.take_screenshot(payer_page, moment="maker_ticks_payer_rows")
    await payer_page.context.close()
    run.check_no_page_errors()
    return {"invoice_id": invoice_id, "saved_assets_by_chain": saved_assets,
            "offered_pairs": list_offered_pairs(invoice), "screenshots": run.screenshot_paths}  # fmt: skip


async def scenario_coin_priced_usdc_maker_leaves_two_networks_then_switches_to_arbitrum(
    context: ForkStack, *, browser: Browser
) -> dict[str, object]:  # fmt: skip
    """7. Currency USDC takes the maker to one network; the maker moves it to Arbitrum and creates."""
    run = BrowserScenarioRun(stack=context, browser=browser, scenario_name="coin_priced_switch")
    account_page = await run.open_account_page()
    await account_page.goto(f"{PUBLIC_BASE_URL}/")
    await expect(account_page.locator("#account_sheet_trigger")).to_have_text(re.compile(r"^@"))
    await expect(account_page.locator("#create_button")).to_be_enabled()
    await expect(account_page.locator("#accepted_networks_summary")).to_contain_text(POLYGON_NETWORK_NAME)
    await expect(account_page.locator("#accepted_networks_summary")).to_contain_text(ARBITRUM_NETWORK_NAME)
    await run.take_screenshot(account_page, moment="coin_priced_two_networks")
    await account_page.click("#invoice_options_button")
    await account_page.click("#currency_select")
    await account_page.get_by_role("option", name="USDC", exact=True).click()
    await account_page.click("#invoice_options_done_button")
    await expect(account_page.locator("#invoice_options_sheet")).to_have_count(0)
    # The coin-priced link names one network: the first that lists USDC.
    await expect(account_page.locator("#accepted_networks_summary")).to_have_text(f"on {POLYGON_NETWORK_NAME}")
    await expect(account_page.locator("#accepted_coins_summary")).to_have_text("USDC")
    await run.take_screenshot(account_page, moment="coin_priced_one_network")
    await account_page.click("#accepted_coins_button")
    polygon_toggle = account_page.get_by_test_id(f"accepted_network_toggle_{POLYGON_CHAIN.chain_key}")
    arbitrum_toggle = account_page.get_by_test_id(f"accepted_network_toggle_{ARBITRUM_CHAIN.chain_key}")
    await expect(polygon_toggle).to_have_attribute("aria-pressed", "true")
    await expect(arbitrum_toggle).to_have_attribute("aria-pressed", "false")
    await arbitrum_toggle.click()
    await expect(arbitrum_toggle).to_have_attribute("aria-pressed", "true")
    await expect(polygon_toggle).to_have_attribute("aria-pressed", "false")
    await account_page.click("#accepted_coins_done_button")
    await expect(account_page.locator("#accepted_networks_summary")).to_have_text(f"on {ARBITRUM_NETWORK_NAME}")
    await expect(account_page.locator("#accepted_coins_summary")).to_have_text("USDC")
    await account_page.fill("#amount_input", "5")
    await run.take_screenshot(account_page, moment="coin_priced_arbitrum")
    await account_page.click("#create_button")
    link_url = await run.read_link_from_share_overlay(account_page, who="maker")
    invoice_id = PAGES.read_invoice_id(link_url)
    invoice = await context.api.read_invoice(invoice_id)
    CHECKS.require(
        dict(invoice["chain"])["id"] == ARBITRUM_CHAIN.chain_key,
        message=f"coin-priced invoice chain {invoice['chain']}",
    )
    CHECKS.require(dict(invoice["asset"])["symbol"] == "USDC", message=f"coin-priced invoice asset {invoice['asset']}")  # ty: ignore[no-matching-overload]
    CHECKS.require(
        invoice["price"] == {"amount": "5", "currency": "USDC"}, message=f"coin-priced invoice price {invoice['price']}"
    )
    # A coin-priced invoice may ask its amount only once the payer's tap starts the quote.
    CHECKS.require(
        invoice["amount_due"] is None or Decimal(str(invoice["amount_due"])) == 5,
        message=f"coin-priced amount {invoice['amount_due']}",
    )
    CHECKS.require(
        (await read_invoice_row(context, invoice_id))["chain_key"] == ARBITRUM_CHAIN.chain_key,
        message="coin-priced stored chain",
    )
    await account_page.context.close()
    run.check_no_page_errors()
    return {"invoice_id": invoice_id, "chain": ARBITRUM_CHAIN.chain_key, "status": invoice["status"],
            "screenshots": run.screenshot_paths}  # fmt: skip


def read_window_seconds(invoice: dict[str, object], *, since: datetime) -> float:
    return (datetime.fromisoformat(str(invoice["expires_at"])) - since).total_seconds()


async def scenario_each_network_takes_its_own_window_and_shortfall(context: ForkStack) -> dict[str, object]:
    """8. Per-network defaults (API): the account saves 60 minutes and 0.5% on Polygon and 20 minutes and 2% on
    Arbitrum. An invoice offering both, made without terms, waits for the pick with the longer window, snapshots both,
    and on the pick takes the picked network's window (restarted from the pick) and shortfall; a settings change after
    it was made moves nothing; a one-network invoice takes its network's at once. Cleared at the end."""
    polygon_key, arbitrum_key = POLYGON_CHAIN.chain_key, ARBITRUM_CHAIN.chain_key

    async def save_defaults(terms_by_chain: dict[str, tuple[int | None, str | None]]) -> None:
        chain_settings = {
            chain_key: {"invoice_lifetime_seconds": lifetime_seconds, "underpayment_tolerance_percent": tolerance}
            for chain_key, (lifetime_seconds, tolerance) in terms_by_chain.items()
        }
        reply = await context.http_client.patch(
            f"{API_URL}/account", headers=context.api.account_headers, json={"chain_settings": chain_settings}
        )
        CHECKS.require(reply.status_code == 200, message=f"PATCH /account: {reply.status_code} {reply.text}")

    async def create_account_invoice(**fields: object) -> dict[str, object]:
        reply = await context.http_client.post(
            f"{API_URL}/invoices", headers=context.api.account_headers,
            json={"price": {"amount": "3", "currency": "USD"}, "destination_address": Account.create().address,
                  **fields},
        )  # fmt: skip
        CHECKS.require(reply.status_code == 201, message=f"account invoice: {reply.status_code} {reply.text}")
        return reply.json()

    await save_defaults({polygon_key: (3600, "0.5"), arbitrum_key: (1200, "2")})
    try:
        both = await create_account_invoice(accepted_assets={arbitrum_key: ["USDC"], polygon_key: ["USDC"]})
        created_at = datetime.fromisoformat(str(both["created_at"]))
        CHECKS.require(abs(read_window_seconds(both, since=created_at) - 3600) < 5,
              message=f"the two-network invoice waits {read_window_seconds(both, since=created_at)} s for the pick")  # fmt: skip
        CHECKS.require(
            re.fullmatch(r"inv_[0-9A-Za-z]+", str(both["id"])) is not None, message=f"not an invoice id: {both['id']}"
        )
        stored_terms_sql = f"payment_terms_by_chain -> '{arbitrum_key}'"
        snapshot = await context.database.run_sql(
            f"SELECT {stored_terms_sql} ->> 'lifetime_seconds', {stored_terms_sql} ->> 'accuracy_percent' FROM invoices WHERE id = '{both['id']}'",  # noqa: S608
        )
        stored_lifetime_text, stored_accuracy_text = snapshot.split("|")
        CHECKS.require(stored_lifetime_text == "1200" and Decimal(stored_accuracy_text) == Decimal(2),
              message=f"the stored Arbitrum terms: {snapshot}")  # fmt: skip
        # Changed after the invoice was made: the invoice keeps what it was made with.
        await save_defaults({arbitrum_key: (900, "1")})
        picked_at = datetime.now(UTC)
        picked = await pick_pair(context, str(both["id"]), chain=ARBITRUM_CHAIN)
        CHECKS.require(picked.status_code == 200, message=f"pick: {picked.status_code} {picked.text}")
        picked_account_view = await context.api.read_invoice(str(both["id"]))
        CHECKS.require(Decimal(str(picked_account_view["underpayment_tolerance_percent"])) == Decimal(2),
              message=f"picked shortfall {picked_account_view['underpayment_tolerance_percent']}")  # fmt: skip
        CHECKS.require(abs(read_window_seconds(picked_account_view, since=picked_at) - 1200) < 10,
              message=f"the picked window is {read_window_seconds(picked_account_view, since=picked_at)} s, wanted 1200")  # fmt: skip
        one = await create_account_invoice(accepted_assets={polygon_key: ["USDC"]})
        CHECKS.require(Decimal(str(one["underpayment_tolerance_percent"])) == Decimal("0.5")
              and abs(read_window_seconds(one, since=datetime.fromisoformat(str(one["created_at"]))) - 3600) < 5,
              message=f"the one-network invoice: {one['underpayment_tolerance_percent']}%, {one['expires_at']}")  # fmt: skip
        return {"two_network_invoice_id": both["id"], "one_network_invoice_id": one["id"], "snapshot": snapshot}
    finally:
        await save_defaults({polygon_key: (None, None), arbitrum_key: (None, None)})


class MixedNetworkScenarios:
    """This flow's scenarios: the API's first, then the browser's, in one Chromium."""

    def __init__(self, stack: ForkStack, *, browser: Browser) -> None:
        self.stack = stack
        self.browser = browser
        # Made at import, so the stack's warm-up gives each the native coin.
        self.stack.accounts.add(*MIXED_PAYER_ACCOUNTS)

    def scenarios(self) -> Scenarios:
        return {
            "scenario_estimates_follow_the_stored_first_chain_and_each_networks_own_feed": partial(
                scenario_estimates_follow_the_stored_first_chain_and_each_networks_own_feed, self.stack
            ),
            "scenario_each_network_takes_its_own_window_and_shortfall": partial(
                scenario_each_network_takes_its_own_window_and_shortfall, self.stack
            ),
            "scenario_quantity_one_link_races_two_networks_and_frees_the_slot_after_expiry": partial(
                scenario_quantity_one_link_races_two_networks_and_frees_the_slot_after_expiry,
                self.stack,
                browser=self.browser,
            ),
            "scenario_visitor_invoice_paid_in_arbitrum_usdc_and_swept": partial(
                scenario_visitor_invoice_paid_in_arbitrum_usdc_and_swept, self.stack, browser=self.browser
            ),
            "scenario_visitor_invoice_paid_in_polygon_usdc_and_swept": partial(
                scenario_visitor_invoice_paid_in_polygon_usdc_and_swept, self.stack, browser=self.browser
            ),
            "scenario_pair_is_one_way_and_a_racing_second_pick_is_refused": partial(
                scenario_pair_is_one_way_and_a_racing_second_pick_is_refused, self.stack, browser=self.browser
            ),
            "scenario_maker_ticks_coins_per_network_and_they_are_saved_exactly": partial(
                scenario_maker_ticks_coins_per_network_and_they_are_saved_exactly, self.stack, browser=self.browser
            ),
            "scenario_coin_priced_usdc_maker_leaves_two_networks_then_switches_to_arbitrum": partial(
                scenario_coin_priced_usdc_maker_leaves_two_networks_then_switches_to_arbitrum,
                self.stack,
                browser=self.browser,
            ),
        }


async def main() -> int:
    command = FlowCommand(flow_name="mixed_network_flow", description=(__doc__ or "").splitlines()[0])
    options = command.parse_options()
    stack = ForkStack(options.scratch_folder, keep_stack=options.keep_stack)
    if stack.chains.selection != "mixed":
        command.parser.error("run with PAY_E2E_FORK_CHAIN=mixed: this run needs both forks")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        try:
            scenarios = command.select_scenarios(
                MixedNetworkScenarios(stack, browser=browser).scenarios(), scenario_names=options.scenario_names
            )
            return await stack.run_scenarios(scenarios, browser=browser)
        finally:
            await browser.close()


if __name__ == "__main__":
    sys.exit(uvloop.run(main()))
